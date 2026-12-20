"""Temporary routing for the dedicated HTTPS proxy during a web-only rollout."""

import re
import time
from contextlib import contextmanager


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
