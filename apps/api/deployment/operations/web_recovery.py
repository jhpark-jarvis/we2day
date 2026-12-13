"""Recover a running but unresponsive WE2DAY web container on its single VM."""

import argparse
import http.client
import json
import os
import re
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

WEB = "we2day-web-1"
API = "we2day-api-1"
WEB_PORT = 3200
COOLDOWN_SECONDS = 30 * 60
WARMUP_SECONDS = 90
# Docker probes every 30 seconds. A stale result needs an independent HTTP check.
HEALTH_FRESH_SECONDS = 45
INSPECT_FIELDS = (
    "[{{json .Id}},{{json .Name}},{{json .State}},"
    '{{json (index .Config.Labels "com.docker.compose.project")}},'
    '{{json (index .Config.Labels "com.docker.compose.service")}},'
    "{{json .HostConfig.PortBindings}}]"
)


def local_web_probe():
    """Read only the fixed web container on the same local engine as the unit."""
    connection = http.client.HTTPConnection("localhost", timeout=3)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(3)
            sock.connect("/var/run/docker.sock")
            connection.sock = sock
            connection.request("GET", f"/containers/{WEB}/json", headers={"Connection": "close"})
            with connection.getresponse() as response:
                if response.status != 200:
                    return None
                # Inspect includes runtime configuration. Never log, persist or return it.
                raw = response.read(512 * 1024 + 1)
                if len(raw) > 512 * 1024:
                    return None
                data = json.loads(raw)
    finally:
        connection.close()
    labels = data["Config"]["Labels"]
    state = data["State"]
    if (
        data["Name"] != f"/{WEB}"
        or labels["com.docker.compose.project"] != "we2day"
        or labels["com.docker.compose.service"] != "web"
        or data["HostConfig"]["PortBindings"]
        != {"3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(WEB_PORT)}]}
        or not re.fullmatch(r"[0-9a-f]{64}", data["Id"])
        or state["Status"] != "running"
        or not recently_healthy(state["Health"])
    ):
        return None
    return data["Id"], state


def inspect_container(name, service):
    # Only skip the CLI for a recent success. All restart decisions still require
    # full independent CLI validation of both containers and direct HTTP probes.
    if (name, service) == (WEB, "web") and hasattr(socket, "AF_UNIX"):
        try:
            probe = local_web_probe()
            if probe:
                return probe
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ):
            pass
    output = subprocess.check_output(
        ["/usr/bin/docker", "container", "inspect", "--format", INSPECT_FIELDS, name],
        timeout=5,
        text=True,
        stderr=subprocess.DEVNULL,
    )
    container_id, actual_name, state, project, role, bindings = json.loads(output)
    if (
        actual_name != f"/{name}"
        or project != "we2day"
        or role != service
        or not re.fullmatch(r"[0-9a-f]{64}", container_id)
        or (
            service == "web"
            and bindings != {"3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(WEB_PORT)}]}
        )
    ):
        raise ValueError("unexpected_container")
    return container_id, state


def web_response():
    # No proxy, redirects, credentials or user content. Only HTTP response headers matter.
    connection = http.client.HTTPConnection("127.0.0.1", WEB_PORT, timeout=6)
    try:
        connection.request("GET", "/login", headers={"Connection": "close"})
        with connection.getresponse() as response:
            return response.status
    except (OSError, http.client.RemoteDisconnected):
        return None
    finally:
        connection.close()


def state_file(path, value=None):
    if path.is_symlink():
        raise ValueError("state_symlink")
    if value is None:
        try:
            result = json.loads(path.read_text())
        except FileNotFoundError:
            return {"last_attempt": 0, "awaiting_health": False}
        if (
            type(result["last_attempt"]) is not int
            or result["last_attempt"] < 0
            or type(result["awaiting_health"]) is not bool
        ):
            raise ValueError("invalid_state")
        return result
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(value, file)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def pressure_snapshot(pid):
    def read(path):
        try:
            return Path(path).read_text().strip()
        except OSError:
            return None

    snapshot = {
        "load_average": os.getloadavg(),
        "pressure": {kind: read(f"/proc/pressure/{kind}") for kind in ("cpu", "memory", "io")},
        "memory_kib": {
            key: int(value.split()[0])
            for line in (read("/proc/meminfo") or "").splitlines()
            for key, _, value in [line.partition(":")]
            if key in {"MemAvailable", "SwapFree"}
        },
    }
    cgroup = next(
        (
            line[4:]
            for line in (read(f"/proc/{pid}/cgroup") or "").splitlines()
            if line.startswith("0::/")
        ),
        "",
    )
    if cgroup and ".." not in Path(cgroup).parts:
        directory = Path("/sys/fs/cgroup") / cgroup
        snapshot["web_cgroup"] = {
            field: read(directory / field)
            for field in (
                "memory.current",
                "memory.events",
                "memory.swap.current",
                "cpu.stat",
                "io.stat",
            )
        }
    return snapshot


def emit(result, **details):
    print(json.dumps({"result": result, **details}), flush=True)


def candidate(state):
    health = state.get("Health", {})
    return (
        state["Status"] == "running"
        and health.get("Status") == "unhealthy"
        and health.get("FailingStreak", 0) >= 3
        and (datetime.now(UTC) - datetime.fromisoformat(state["StartedAt"])).total_seconds()
        >= WARMUP_SECONDS
    )


def recently_healthy(health):
    log = health.get("Log") or []
    if health.get("Status") != "healthy" or not log or log[-1].get("ExitCode") != 0:
        return False
    try:
        ended = datetime.fromisoformat(log[-1]["End"])
        age = (datetime.now(UTC) - ended).total_seconds()
    except (KeyError, TypeError, ValueError):
        return False
    return 0 <= age <= HEALTH_FRESH_SECONDS


def run(path):
    web_id, web = inspect_container(WEB, "web")
    if web["Status"] != "running":
        emit("web_not_running", status=web["Status"])
        return 0  # Respect intentional stops and Docker's exit restart policy.

    state = state_file(path)
    if not state["awaiting_health"] and recently_healthy(web.get("Health", {})):
        emit("healthy", source="container_probe")
        return 0

    response = web_response()
    if response == 200 and web.get("Health", {}).get("Status") == "healthy":
        if state["awaiting_health"]:
            state_file(path, {**state, "awaiting_health": False})
        emit("recovered" if state["awaiting_health"] else "healthy")
        return 0
    if response is not None or not candidate(web):
        emit("no_restart", health=web.get("Health", {}).get("Status"), http_status=response)
        return 0 if response == 200 or web.get("Health", {}).get("Status") == "starting" else 1

    api_id, api = inspect_container(API, "api")
    if api["Status"] != "running" or api.get("Health", {}).get("Status") != "healthy":
        emit("api_not_healthy")
        return 1
    now = int(datetime.now(UTC).timestamp())
    if state["awaiting_health"] or now - state["last_attempt"] < COOLDOWN_SECONDS:
        emit("restart_inhibited", awaiting_health=state["awaiting_health"])
        return 1

    # Observe one more transport failure and revalidate the same instances before restarting.
    if web_response() is not None:
        emit("web_responded")
        return 0
    current_api_id, current_api = inspect_container(API, "api")
    current_web_id, current_web = inspect_container(WEB, "web")
    if (
        current_api_id != api_id
        or current_api["StartedAt"] != api["StartedAt"]
        or current_api["Status"] != "running"
        or current_api.get("Health", {}).get("Status") != "healthy"
        or current_web_id != web_id
        or current_web["StartedAt"] != web["StartedAt"]
        or not candidate(current_web)
    ):
        emit("container_changed")
        return 0

    # Persist the attempt first. A timeout or a failed restart must not trigger a loop.
    state_file(path, {"last_attempt": now, "awaiting_health": True})
    emit(
        "restart_attempt",
        health_failures=current_web["Health"]["FailingStreak"],
        resources=pressure_snapshot(current_web["Pid"]),
    )
    subprocess.run(
        ["/usr/bin/docker", "container", "restart", "--time", "10", web_id],
        check=True,
        timeout=25,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    emit("restart_requested")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    try:
        return run(args.state)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ) as error:
        emit("check_failed", error_type=type(error).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
