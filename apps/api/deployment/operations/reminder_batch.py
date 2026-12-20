"""Run one isolated notification batch. Never retry an uncertain delivery."""

import argparse
import hashlib
import http.client
import json
import re
import socket
import subprocess
import time
from contextlib import suppress
from pathlib import Path

NAME = "we2day-reminder-worker-1"
SERVICE = "reminder-worker"
STATE = Path("/var/lib/we2day-reminders")
RUNTIME = Path("/run/we2day-reminders")
FILES = (".env", "compose.yaml", "worker.env", "supabase-ca.crt")


def engine_request(method, path, timeout):
    """One bounded local engine request. Never retry a possible start."""
    conn = http.client.HTTPConnection("localhost", timeout=timeout)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect("/var/run/docker.sock")
            conn.sock = sock
            conn.request(method, path, headers={"Connection": "close"})
            with conn.getresponse() as response:
                return response.status, response.read(512 * 1024)
    finally:
        conn.close()


def inspect_worker(timeout=3):
    """Inspect the fixed local service. Discard configuration including secrets."""
    status, body = engine_request("GET", f"/containers/{NAME}/json", timeout)
    if status == 404:
        return None
    if status != 200:
        raise RuntimeError("engine")
    return checked(json.loads(body))


def run_worker(worker_id, timeout, report):
    # Use the inspected immutable ID for both calls. The final inspect also
    # checks the start timestamp, so an old exit code cannot mean success.
    if not re.fullmatch("[a-f0-9]{64}", worker_id):
        raise ValueError("worker ID")
    start = time.monotonic()
    path = f"/containers/{worker_id}"
    status, _ = engine_request("POST", path + "/start", timeout)
    report["start_ms"] = round(1000 * (time.monotonic() - start))
    if status != 204:
        raise RuntimeError("start")
    report["stage"] = "wait"
    remaining = timeout - (time.monotonic() - start)
    if remaining <= 0:
        raise TimeoutError
    status, body = engine_request("POST", path + "/wait?condition=not-running", remaining)
    result = json.loads(body) if status == 200 else {}
    code = result.get("StatusCode")
    if type(code) is not int or code != 0 or result.get("Error"):
        raise RuntimeError("worker exit")


def checked(data):
    config, host, state = data["Config"], data["HostConfig"], data["State"]
    labels = config["Labels"]
    if not (
        data["Name"] == "/" + NAME
        and re.fullmatch("[a-f0-9]{64}", data["Id"])
        and labels["com.docker.compose.project"] == "we2day"
        and labels["com.docker.compose.service"] == SERVICE
        and labels["com.docker.compose.oneoff"].lower() == "false"
        and config["Cmd"] == ["python", "-m", "we2day_api.reminder_worker"]
        and host["ReadonlyRootfs"]
        and not host["Privileged"]
        and host["RestartPolicy"]["Name"] == "no"
        and state["Status"] in ("created", "exited")
        and not state["Running"]
    ):
        raise RuntimeError("unexpected worker")
    return data["Id"], state["Status"], state["ExitCode"], state["StartedAt"]


def release_revision():
    """Ignore only a literal web image in the standalone, non-secret release file."""
    env = Path(".env")
    compose = Path("compose.yaml")
    if env.stat().st_size > 8192 or compose.stat().st_size > 65536:
        return None
    config = compose.read_bytes()
    if config.count(b"WE2DAY_WEB_IMAGE") != 1 or not re.search(
        rb"(?m)^  web:\r?\n    <<: \*runtime\r?\n    image: '\${WE2DAY_WEB_IMAGE:\?", config
    ):
        return None
    data = env.read_bytes()
    # Unknown layout, interpolation or multi-line values retain full invalidation.
    keys = {
        b"WE2DAY_" + key
        for key in (b"API_IMAGE", b"WEB_IMAGE", b"SITE_ORIGIN", b"ALLOWED_ORIGINS", b"WEB_PORT")
    }
    lines = data.splitlines()
    if len(lines) != len(keys) or {line.partition(b"=")[0] for line in lines} != keys:
        return None
    for line in lines:
        name, _, value = line.partition(b"=")
        if name == b"WE2DAY_ALLOWED_ORIGINS":
            if not re.fullmatch(rb"""('?)\["[a-zA-Z0-9./:_-]+"\]\1""", value):
                return None
        elif not re.fullmatch(rb"[a-zA-Z0-9.:_/@-]+", value):
            return None
    return hashlib.sha256(
        b"\n".join(line for line in lines if not line.startswith(b"WE2DAY_WEB_IMAGE="))
    ).hexdigest()


def revision():
    result = []
    for name in FILES:
        path = Path(name)
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("missing input")
        stat = path.stat()
        result.append([stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])
    # Keep tracking compose, worker.env and CA rotation by inode and timestamps.
    result[0] = release_revision() or result[0]
    return result


def write(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(path)


def docker(*args, timeout):
    subprocess.run(
        ["/usr/bin/docker", "--host=unix:///var/run/docker.sock", *args],
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )


def execute(prepare, report):
    started = time.monotonic()
    report["stage"] = "inspect"
    files = revision()
    # Allow a cold engine to page in on the first read. Keep later checks short.
    worker = inspect_worker(timeout=7)
    stamp = STATE / "worker.json"
    existing = json.loads(stamp.read_text()) if stamp.is_file() else None
    if not worker or existing != [worker[0], files]:
        report["stage"] = "create"
        docker(
            "compose",
            "-f",
            "compose.yaml",
            "--profile",
            "reminders",
            "create",
            "--no-build",
            "--force-recreate",
            SERVICE,
            timeout=28,
        )
        worker = inspect_worker()
        if not worker or worker[1] != "created" or files != revision():
            raise RuntimeError("unverified creation")
        write(stamp, [worker[0], files])
    else:
        report["reuse"] = True
    if not prepare:
        report["stage"] = "inputs"
        if files != revision():
            raise RuntimeError("input changed")
        # Reserve time for the final inspection and status write before systemd's 120s limit.
        remaining = 112 - (time.monotonic() - started)
        if remaining < 76:
            raise TimeoutError
        report["stage"] = "start"
        run_worker(worker[0], min(remaining, 100 if report["reuse"] else 76), report)
        report["stage"] = "finish"
        finished = inspect_worker()
        if not finished or finished[:3] != (worker[0], "exited", 0) or finished[3] == worker[3]:
            raise RuntimeError("unverified exit")
    report["stage"] = "prepared" if prepare else "done"


def sample():
    cpu = Path("/proc/stat").read_text().splitlines()[0].split()[1:9]
    vm = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
    mem = re.search(r"(?m)^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())
    return {
        "cpu": list(map(int, cpu)),
        "mem_mib": int(mem[1]) // 1024,
        **{key: int(vm[key]) for key in ("pgmajfault", "pswpin", "pswpout")},
    }


def delta(before, after):
    ticks = [b - a for a, b in zip(before["cpu"], after["cpu"], strict=True)]
    if len(ticks) != 8 or sum(ticks) <= 0 or min(ticks) < 0:
        return {}
    return {
        "steal_pct": round(100 * ticks[7] / sum(ticks), 1),
        "iowait_pct": round(100 * ticks[4] / sum(ticks), 1),
        **{key: after[key] - before[key] for key in ("pgmajfault", "pswpin", "pswpout")},
    }


def record(report, before):
    # A delayed run and its successor can finish within the same minute.
    last = RUNTIME / "last.json"
    slot = report["ts"] // 60 % 60
    previous = None
    with suppress(Exception):
        moment, previous = json.loads(last.read_text())
        slot = (previous.get("slot", moment // 60) + 1) % 60
    after = {}
    with suppress(Exception):
        after = sample()
        report["mem_mib"] = after["mem_mib"]
        if before:
            report["batch"] = delta(before, after)
        if previous and "cpu" in previous and 0 < report["ts"] - moment <= 120:
            report["interval_s"] = report["ts"] - moment
            report["interval"] = delta(previous, after)
    with suppress(OSError):
        write(RUNTIME / f"minute-{slot:02}.json", report)
        write(last, [report["ts"], {**after, "slot": slot}])


def main(prepare=False):
    import fcntl

    start = time.monotonic()
    report = {"stage": "lock", "reuse": False, "started_at": int(time.time())}
    before = None
    with suppress(Exception):
        before = sample()
    try:
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            execute(prepare, report)
    except Exception as exc:
        # Never log process arguments, error bodies or credentials.
        reason = "validation"
        if isinstance(exc, BlockingIOError) and report["stage"] == "lock":
            reason = "busy"
        elif isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
            reason = "timeout"
        elif isinstance(exc, subprocess.CalledProcessError):
            reason = "compose"
        elif isinstance(exc, (OSError, http.client.HTTPException)):
            reason = "connection"
        report["reason"] = reason
        print(
            json.dumps({"failed": report["stage"], "reason": reason, "prepare": prepare}),
            flush=True,
        )
        return 1
    finally:
        if not prepare and report["stage"] != "lock":
            report.update(ts=int(time.time()), duration_ms=round(1000 * (time.monotonic() - start)))
            record(report, before)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", action="store_true", help="Prepare only, never send")
    raise SystemExit(main(parser.parse_args().prepare))
