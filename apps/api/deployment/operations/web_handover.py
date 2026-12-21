"""Temporary routing for the dedicated HTTPS proxy during a web-only rollout."""

import os
import re
import stat
import time
from contextlib import contextmanager
from pathlib import Path


def reserve_host(path: Path):
    """Hold the same advisory lock for image loading, rollout and history review."""
    import fcntl

    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("regular lock file required")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return os.fdopen(fd, "r+b")
    except BaseException:
        os.close(fd)
        raise


def host_sample(proc=Path("/proc")):
    """Read cheap kernel counters. No journal scans or container engine calls."""

    def avg10(kind, group):
        lines = (proc / "pressure" / kind).read_text().splitlines()
        row = next(line.split() for line in lines if line.startswith(group + " "))
        return float(dict(pair.split("=", 1) for pair in row[1:])["avg10"])

    try:
        memory = (proc / "meminfo").read_text().splitlines()
        free = int(next(s for s in memory if s.startswith("MemAvailable:")).split()[1])
        counts = dict(line.split() for line in (proc / "vmstat").read_text().splitlines())
        return {
            "available_mib": free // 1024,
            "memory_full": avg10("memory", "full"),
            "io_full": avg10("io", "full"),
            "io_some": avg10("io", "some"),
            "cpu_some": avg10("cpu", "some"),
            "swap_in": int(counts["pswpin"]),
            "major_faults": int(counts["pgmajfault"]),
        }
    except (OSError, ValueError, KeyError, StopIteration, IndexError):
        return None


def has_capacity(sample, *, minimum_mib=255):
    return bool(
        sample
        and sample["available_mib"] >= minimum_mib
        and 0 <= sample["memory_full"] < 5
        and 0 <= sample["io_full"] < 10
        and 0 <= sample["io_some"] < 25
        and 0 <= sample["cpu_some"] < 30
        and sample["swap_in"] >= 0
        and sample["major_faults"] >= 0
    )


def await_preflight(*, timeout=300, sample=host_sample, eligible=lambda: True):
    """Wait for three quiet readings including two complete paging intervals."""
    deadline = time.monotonic() + timeout
    consecutive = 0
    previous = None
    previous_at = 0.0
    while time.monotonic() < deadline:
        current = sample()
        now = time.monotonic()
        if not has_capacity(current):
            consecutive = 0
        elif consecutive and previous:
            elapsed = now - previous_at
            # A cold read burst can precede the 10-second PSI moving average.
            quiet = (
                0 < elapsed <= 6
                and 0 <= current["swap_in"] - previous["swap_in"] < 128 * elapsed
                and 0 <= current["major_faults"] - previous["major_faults"] < 250 * elapsed
            )
            consecutive = consecutive + 1 if quiet else 1
        else:
            consecutive = 1
        if consecutive >= 3 and now < deadline and eligible():
            return current
        previous, previous_at = current, now
        time.sleep(min(3, max(0, deadline - now)))
    raise TimeoutError("host busy, preparation deferred")


def check_web(probe, *, limit=3.0):
    """A slow first request must stop the rollout, even if later requests succeed."""
    timings = {}
    for path in ("/", "/login"):
        start = time.monotonic()
        result = probe(path)
        elapsed = time.monotonic() - start
        if result != (200, None) or elapsed >= limit:
            raise RuntimeError(f"unexpected primary response on {path} after {elapsed:.3f}s")
        timings[path] = round(elapsed * 1000)
    return timings


def standby_config(original: bytes, port: int, marker: str) -> bytes:
    """Only transform the reviewed, single-backend nginx template."""
    if type(port) is not int or not 1024 <= port <= 65535 or port == 3200:
        raise ValueError("invalid standby port")
    if not re.fullmatch("[a-f0-9]{16}", marker):
        raise ValueError("invalid marker")
    backend = b"server 127.0.0.1:3200;"
    target = b"proxy_pass http://we2day_web;"
    group = b"upstream we2day_web {"
    if (
        original.count(backend) != 1
        or original.count(group) != 1
        or original.count(target) != 1
        or not re.search(rb"upstream\s+we2day_web\s*\{\s*server 127\.0\.0\.1:3200;", original)
        or re.search(rb"(?im)^\s*(?:add_header|proxy_next_upstream)\s+", original)
        or b"X-We2day-Handover" in original
    ):
        raise ValueError("unexpected upstream or header policy")
    # Never enable retries of already forwarded, non-idempotent requests.
    return (
        original.replace(
            group,
            b"map $upstream_addr $handover_marker {\n"
            + f'        default "fallback";\n        "127.0.0.1:{port}" "{marker}";\n'.encode()
            + b"    }\n    "
            + group,
        )
        .replace(
            backend, f"server 127.0.0.1:{port};\n        server 127.0.0.1:3200 backup;".encode()
        )
        .replace(
            target,
            target
            + b"\n            proxy_next_upstream error;"
            + b"\n            add_header X-We2day-Handover $handover_marker always;",
        )
    )


def await_route(probe, drained, marker, *, timeout=120):
    """Require fresh connections on the intended route and no old workers."""
    deadline = time.monotonic() + timeout
    matches = 0
    while time.monotonic() < deadline:
        try:
            matches = matches + 1 if probe() == (200, marker) else 0
            if matches >= 2 and drained():
                return
        except (OSError, TimeoutError):
            matches = 0
        time.sleep(0.5)
    raise TimeoutError("proxy has not switched or old requests have not drained")


@contextmanager
def handover(proxy, standby, *, timeout=120):
    """Keep the standby alive if neither the primary nor its rollback is ready.

    start returns a verified loopback port. install validates and atomically swaps
    the expected config. reload returns a predicate for the old workers exiting.
    probe uses fresh HTTPS connections and reports (status, marker or None).
    """
    import secrets

    original = proxy.read()
    marker = secrets.token_hex(8)
    release = True
    try:
        port = standby.start()
        temporary = standby_config(original, port, marker)
        proxy.install(original, temporary)
        release = False
        try:
            try:
                drained = proxy.reload()
                await_route(proxy.probe, drained, marker, timeout=timeout)
            finally:
                # Keep only the stable endpoint on disk even during replacement.
                proxy.install(temporary, original)
            standby.check()
            yield
        finally:
            if proxy.read() != original or not proxy.primary_ready():
                raise RuntimeError("keep standby running until primary is recovered")
            drained = proxy.reload()
            await_route(proxy.probe, drained, None, timeout=timeout)
            release = True
    finally:
        if release:
            standby.stop()
