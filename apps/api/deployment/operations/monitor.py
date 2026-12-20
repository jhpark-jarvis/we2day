"""Host-side health checks with aggregate, credential-free output and bounded calls."""

import argparse
import json
import math
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile
from urllib.request import urlopen


def command(*args):
    return subprocess.check_output(args, text=True, timeout=15, stderr=subprocess.DEVNULL)


def backup_health(value, now):
    success = datetime.fromisoformat(value["last_success"])
    return (
        value["state"] in {"completed", "already_completed"}
        and success.tzinfo is not None
        and timedelta(0) <= now - success <= timedelta(hours=36)
    )


def ai_usage(timeout=15):
    processes = []
    try:
        logs = subprocess.Popen(
            ["docker", "logs", "--since", "24h", "--tail", "10000", "we2day-api-1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        processes.append(logs)
        summary = subprocess.Popen(
            [
                "docker",
                "exec",
                "-i",
                "we2day-api-1",
                "/app/.venv/bin/python",
                "-m",
                "we2day_api.ai_metrics",
            ],
            stdin=logs.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        processes.append(summary)
        logs.stdout.close()
        output = summary.communicate(timeout=timeout)[0]
        logs.wait(timeout=1)
        if summary.returncode or logs.returncode or len(output) > 65536:
            raise ValueError("AI aggregate unavailable")
        value = json.loads(output)
        if set(value) != {"versions", "accepted", "ignored", "truncated"}:
            raise ValueError("Invalid aggregate")
        return {"status": "ok", "window_hours": 24, "max_lines": 10000, **value}
    except Exception:
        # Older rollback images lack this optional module. Health checks still run.
        return {"status": "unavailable"}
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()  # Only the CLI children started above, never the API container.
            process.wait(timeout=2)


def minute_metrics(now, directory=Path("/run/we2day-reminders"), *, timeline=None):
    """Summarize the existing ring, never copy raw jobs or error details into status."""
    rows = []
    intervals = []
    slots = set()
    for minute in range(60):
        path = directory / f"minute-{minute:02d}.json"
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
                continue
            item = json.loads(path.read_bytes())
            age = now.timestamp() - item["ts"]
            duration = item["duration_ms"]
            if not (0 <= age < 3600 and 0 <= duration < 3600000):
                continue
            # A slow or failed run can lose its /proc interval. Keep the job itself.
            rows.append((age, duration, item["stage"] == "done"))
            started = item.get("started_at")
            if type(started) is int and 0 <= item["ts"] - started < 3600:
                slots.add(started // 60)
                if timeline is not None and type(duration) is int:
                    timeline.append(minute_point(item))
            interval = item["interval"]
            steal, wait = interval["steal_pct"], interval["iowait_pct"]
            if 0 <= steal <= 100 and 0 <= wait <= 100:
                intervals.append((steal, wait))
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
    if not rows:
        return {"samples": 0}
    times = sorted(row[1] for row in rows)
    return {
        "samples": len(rows),
        "latest_age_s": int(min(rows)[0]),
        "failed": sum(not row[2] for row in rows),
        "over_minute": sum(duration >= 60000 for duration in times),
        "max_ms": times[-1],
        # Only gaps bracketed by observed starts. Do not infer missed deliveries.
        "start_minutes": len(slots),
        "start_gaps": max(slots) - min(slots) + 1 - len(slots) if slots else None,
        "median_ms": median(times),
        "p95_ms": times[math.ceil(len(rows) * 0.95) - 1],
        "interval_samples": len(intervals),
        "steal_median_pct": median(row[0] for row in intervals) if intervals else None,
        "iowait_median_pct": median(row[1] for row in intervals) if intervals else None,
    }


def minute_point(item):
    """Fixed numeric fields for matching scheduled work to actual worker runs."""
    interval = item.get("interval")
    if not isinstance(interval, dict):
        interval = {}

    def number(value, maximum):
        if type(value) in (int, float) and 0 <= value <= maximum:
            return round(value, 1)
        return None

    return [
        item["started_at"],
        item["duration_ms"],
        int(item["stage"] == "done"),
        number(item.get("mem_mib"), 1048576),
        number(interval.get("steal_pct"), 100),
        number(interval.get("iowait_pct"), 100),
        number(interval.get("pswpin"), 2**32),
        number(interval.get("pswpout"), 2**32),
    ]


def memory_metrics(identity, root=Path("/sys/fs/cgroup/system.slice")):
    """Optional cgroup v2 counters for the sampled container instance."""
    if not re.fullmatch("[0-9a-f]{64}", identity):
        return {}
    group = root / f"docker-{identity}.scope"
    try:
        stats = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
        events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
        return {
            "current_mib": int((group / "memory.current").read_text()) // 1048576,
            "swap_mib": int((group / "memory.swap.current").read_text()) // 1048576,
            "anonymous_mib": int(stats["anon"]) // 1048576,
            "file_mib": int(stats["file"]) // 1048576,
            "limit_hits": int(events["max"]),
            "oom_kills": int(events["oom_kill"]),
        }
    except (OSError, ValueError, KeyError):
        return {}


def container_states(names):
    # Avoid materializing container environment variables and starting a CLI per service.
    if not names:
        return {}
    try:
        output = command(
            "docker",
            "inspect",
            "--type",
            "container",
            "--format",
            "{{.Name}} {{.Id}} {{.State.Running}} {{.State.OOMKilled}} "
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
            *names,
        )
    except subprocess.CalledProcessError as error:
        # A missing container can still leave valid rows for other services.
        output = error.output or ""
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return {}
    states = {}
    for row in output.splitlines():
        fields = row.split()
        if len(fields) == 5 and fields[0].lstrip("/") in names:
            states[fields[0].lstrip("/")] = (
                fields[2:] == ["true", "false", "healthy"],
                memory_metrics(fields[1]),
            )
    return states


def unit_states(timers, services):
    """Read one systemd snapshot, matching units by name even with partial results."""
    states = dict.fromkeys([*timers, *services], False)
    if not states:
        return states
    try:
        output = command("systemctl", "show", "--property=Id,ActiveState,Result", "--", *states)
    except subprocess.CalledProcessError as error:
        output = error.output or ""
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return states
    for block in output.split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name = values.get("Id")
        if name in timers:
            states[name] = values.get("ActiveState") == "active"
        elif name in services:
            states[name] = values.get("Result") == "success"
    return states


def inspect(config, now=None):
    now = now or datetime.now(UTC)
    checks = {}

    def check(name, operation):
        try:
            checks[name] = operation() is True
        except Exception:
            checks[name] = False

    states = container_states(config["containers"])
    for container in config["containers"]:
        checks[container] = states.get(container, (False, {}))[0]
    checks.update(unit_states(config["timers"], config["services"]))
    usage = shutil.disk_usage(config["disk"])
    check("disk", lambda: usage.free >= 2 * 1024**3 and usage.used / usage.total < 0.8)
    check(
        "daily_backup",
        lambda: backup_health(json.loads(Path(config["backup_status"]).read_text()), now),
    )

    def certificate():
        domain = config["domain"]
        with socket.create_connection((domain, 443), timeout=10) as connection:
            with ssl.create_default_context().wrap_socket(
                connection, server_hostname=domain
            ) as tls:
                expires = datetime.strptime(tls.getpeercert()["notAfter"], "%b %d %H:%M:%S %Y %Z")
        return expires.replace(tzinfo=UTC) - now > timedelta(days=21)

    check("https_certificate", certificate)
    started = time.monotonic()
    check("web_response", lambda: urlopen("http://127.0.0.1:3200/login", timeout=10).status == 200)
    elapsed_ms = round((time.monotonic() - started) * 1000)
    # Files from the daily read-only audits; never include original paths or personal rows.
    for field in ["photo_audit", "integrity_audit"]:

        def fresh_report(key=field):
            path = Path(config[key])
            result = json.loads(path.read_text())
            return (
                timedelta(0)
                <= now - datetime.fromtimestamp(path.stat().st_mtime, UTC)
                <= timedelta(hours=36)
                and result["status"] == "ok"
            )

        check(field, fresh_report)
    timeline = []
    report = {
        "format": 1,
        "checked_at": now.isoformat(),
        "status": "ok" if all(checks.values()) else "attention",
        "checks": checks,
        "disk_used_percent": round(usage.used / usage.total * 100, 1),
        "performance": {
            "web_probe_ms": elapsed_ms,
            "memory": {name: data for name, (_, data) in states.items() if data},
            "reminders": minute_metrics(now, timeline=timeline),
            "minute_fields": [
                "start_unix",
                "duration_ms",
                "success",
                "available_mib",
                "steal_pct",
                "iowait_pct",
                "swap_in_pages",
                "swap_out_pages",
            ],
            "minutes": sorted(timeline),
        },
    }
    if "we2day-api-1" in config["containers"]:
        report["ai_usage"] = ai_usage()
    return report


def write_report(path, result):
    if path.is_symlink() or not path.parent.is_dir() or path.parent.is_symlink():
        raise ValueError("private_report_required")
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            os.chmod(temporary, 0o600)
            json.dump(result, file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = inspect(json.loads(args.config.read_text()))
        write_report(args.output, result)
        # Keep the existing systemd journal record compact. No additional poller.
        print(json.dumps(result, separators=(",", ":")))
        return 0 if result["status"] == "ok" else 1
    except Exception:
        print(json.dumps({"status": "failed", "format": 1}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
