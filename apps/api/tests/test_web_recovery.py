import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import TimeoutExpired
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location(
    "web_recovery", Path(__file__).parents[1] / "deployment/operations/web_recovery.py"
)
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


@pytest.fixture
def watchdog(monkeypatch, tmp_path):
    started = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    web = {"StartedAt": started, "Status": "running", "Pid": 42}
    api = {**web, "Health": {"Status": "healthy"}}
    web["Health"] = {"Status": "unhealthy", "FailingStreak": 5}
    inspect = Mock(
        side_effect=lambda _, role: ("a" * 64, web) if role == "web" else ("b" * 64, api)
    )
    probe = Mock(return_value=None)
    restart = Mock()
    monkeypatch.setattr(recovery, "inspect_container", inspect)
    monkeypatch.setattr(recovery, "web_response", probe)
    monkeypatch.setattr(recovery, "pressure_snapshot", lambda _: {"available": 123})
    monkeypatch.setattr(recovery.subprocess, "run", restart)
    return tmp_path / "state.json", web, api, inspect, probe, restart


def test_persistent_web_failure_restarts_only_web_and_waits_until_recovered(watchdog, capsys):
    path, web, _, _, probe, restart = watchdog
    assert recovery.run(path) == 0
    assert probe.call_count == 2
    restart.assert_called_once()
    assert restart.call_args.args[0] == [
        "/usr/bin/docker",
        "container",
        "restart",
        "--time",
        "10",
        "a" * 64,
    ]
    assert "restart_attempt" in capsys.readouterr().out
    assert recovery.run(path) == 1
    assert recovery.state_file(path)["awaiting_health"]
    web["Health"]["Status"] = "healthy"
    web["Health"]["Log"] = [{"ExitCode": 0, "End": datetime.now(UTC).isoformat()}]
    probe.return_value = 200
    checks_before_confirmation = probe.call_count
    assert recovery.run(path) == 0
    assert probe.call_count == checks_before_confirmation + 1
    assert not recovery.state_file(path)["awaiting_health"]
    assert "recovered" in capsys.readouterr().out
    web["Health"]["Status"] = "unhealthy"
    probe.return_value = None
    assert recovery.run(path) == 1
    restart.assert_called_once()


@pytest.mark.parametrize(
    ("age_seconds", "exit_code", "http_checks"), [(5, 0, 0), (70, 0, 1), (5, 1, 1)]
)
def test_recent_docker_success_avoids_duplicate_http(watchdog, age_seconds, exit_code, http_checks):
    path, web, _, _, probe, restart = watchdog
    ended = datetime.now(UTC) - timedelta(seconds=age_seconds)
    web["Health"] = {"Status": "healthy", "Log": [{"ExitCode": exit_code, "End": ended.isoformat()}]}
    probe.return_value = 200
    assert recovery.run(path) == 0
    assert probe.call_count == http_checks
    restart.assert_not_called()


@pytest.mark.parametrize(
    "guard", ["stopped", "warming", "api_unhealthy", "http_500", "responsive_retry", "replacement"]
)
def test_ambiguous_or_maintenance_failure_does_not_restart(watchdog, guard):
    path, web, api, inspect, probe, restart = watchdog
    if guard == "stopped":
        web["Status"] = "exited"
    elif guard == "warming":
        web["StartedAt"] = datetime.now(UTC).isoformat()
    elif guard == "api_unhealthy":
        api["Health"]["Status"] = "unhealthy"
    elif guard == "http_500":
        probe.return_value = 500
    elif guard == "responsive_retry":
        probe.side_effect = [None, 200]
    else:
        inspect.side_effect = [("a" * 64, web), ("b" * 64, api), ("b" * 64, api), ("c" * 64, web)]
    recovery.run(path)
    restart.assert_not_called()
    assert not path.exists()


def test_restart_timeout_and_bad_state_fail_closed(watchdog):
    path, _, _, _, _, restart = watchdog
    restart.side_effect = TimeoutExpired("docker", timeout=25)
    with pytest.raises(TimeoutExpired):
        recovery.run(path)
    assert recovery.run(path) == 1
    restart.assert_called_once()
    path.write_text('{"last_attempt": true, "awaiting_health": false}')
    with pytest.raises(ValueError, match="invalid_state"):
        recovery.run(path)
    restart.assert_called_once()
