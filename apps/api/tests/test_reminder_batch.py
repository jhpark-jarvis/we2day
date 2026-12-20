import importlib.util
import json
import sys
from pathlib import Path
from subprocess import TimeoutExpired
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location(
    "reminder_batch", Path(__file__).parents[1] / "deployment/operations/reminder_batch.py"
)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

ID = "a" * 64
CREATED = (ID, "created", 0, "never")
EXITED = (ID, "exited", 0, "now")


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in batch.FILES:
        Path(name).write_text("private_value")
    monkeypatch.setattr(batch, "STATE", tmp_path)
    monkeypatch.setattr(batch, "RUNTIME", tmp_path)
    monkeypatch.setattr(batch, "inspect_worker", Mock())
    monkeypatch.setattr(batch, "docker", Mock())
    monkeypatch.setattr(
        batch, "engine_request", Mock(side_effect=[(204, b""), (200, b'{"StatusCode":0}')])
    )
    monkeypatch.setitem(sys.modules, "fcntl", Mock(LOCK_EX=2, LOCK_NB=4))
    monkeypatch.setattr(batch, "sample", Mock(side_effect=OSError("private_value")))
    return tmp_path


def test_prepare_reuse_and_rotation(setup, capsys):
    batch.inspect_worker.side_effect = [None, CREATED, CREATED, EXITED, EXITED, CREATED]
    assert batch.main(prepare=True) == 0
    assert batch.docker.call_count == 1
    assert "create" in batch.docker.call_args.args
    assert batch.main() == 0
    assert batch.docker.call_count == 1
    start, wait = batch.engine_request.call_args_list
    assert start.args == ("POST", f"/containers/{ID}/start", 100)
    assert wait.args[:2] == ("POST", f"/containers/{ID}/wait?condition=not-running")
    assert 0 < wait.args[2] <= 100
    Path("worker.env").write_text("different_key")
    assert batch.main(prepare=True) == 0
    assert "create" in batch.docker.call_args.args
    assert batch.docker.call_count == 2
    assert "private_value" not in capsys.readouterr().out
    assert "private_value" not in Path("worker.json").read_text()


def test_web_image_only_release_reuses_worker_with_verified_inputs(setup):
    compose = Path(batch.__file__).parents[1] / "compose.vm.yaml"
    Path("compose.yaml").write_bytes(compose.read_bytes())
    env = Path(".env")
    release = (
        "WE2DAY_API_IMAGE=api:one\nWE2DAY_WEB_IMAGE=web:one\n"
        "WE2DAY_SITE_ORIGIN=https://example.org\nWE2DAY_WEB_PORT=3200\n"
        """WE2DAY_ALLOWED_ORIGINS='["https://example.org"]'\n"""
    )
    env.write_text(release)
    original = batch.revision()
    batch.write(Path("worker.json"), [ID, original])
    batch.inspect_worker.return_value = EXITED
    env.write_text(release.replace("web:one", "web:two"))
    assert batch.main(prepare=True) == 0
    batch.docker.assert_not_called()
    batch.engine_request.assert_not_called()
    assert "example.org" not in Path("worker.json").read_text()
    for change in (
        release.replace("api:one", "api:two"),
        release.replace("api:one", "${WE2DAY_WEB_IMAGE}"),
        release.replace("3200", "3000"),
        release + "WE2DAY_WEB_IMAGE=other\n",
        release + "UNKNOWN=x\n",
    ):
        env.write_text(change)
        assert batch.revision() != original
    env.write_text(release)
    Path("worker.env").write_text("rotated")
    assert batch.revision() != original
    with Path("compose.yaml").open("a") as out:
        out.write("\n# another WE2DAY_WEB_IMAGE reference\n")
    assert batch.release_revision() is None


def test_lock_busy_or_engine_unknown_never_starts(setup):
    sys.modules["fcntl"].flock.side_effect = BlockingIOError()
    assert batch.main() == 1
    batch.inspect_worker.assert_not_called()
    sys.modules["fcntl"].flock.side_effect = None
    batch.inspect_worker.side_effect = TimeoutExpired("private_value", 3)
    assert batch.main() == 1
    batch.docker.assert_not_called()


def test_only_initial_inspection_has_cold_start_allowance(setup):
    batch.inspect_worker.side_effect = [None, CREATED, EXITED]
    assert batch.main() == 0
    initial, created, finished = batch.inspect_worker.call_args_list
    assert initial.kwargs == {"timeout": 7}
    assert not created.kwargs and not finished.kwargs
    assert batch.engine_request.call_count == 2


def test_inputs_rotating_during_inspection_do_not_launch(setup, monkeypatch):
    revision = batch.revision()
    batch.write(Path("worker.json"), [ID, revision])
    batch.inspect_worker.return_value = CREATED
    monkeypatch.setattr(batch, "revision", Mock(side_effect=[revision, []]))
    report = {"reuse": False}
    with pytest.raises(RuntimeError, match="input changed"):
        batch.execute(False, report)
    assert report["stage"] == "inputs"
    batch.engine_request.assert_not_called()


@pytest.mark.parametrize("elapsed", [22, 37, 113])
def test_initial_delay_consumes_the_existing_run_budget(setup, monkeypatch, elapsed):
    batch.write(Path("worker.json"), [ID, batch.revision()])
    batch.inspect_worker.side_effect = [CREATED, EXITED]
    run = Mock()
    monkeypatch.setattr(batch, "run_worker", run)
    monkeypatch.setattr(batch, "time", Mock(monotonic=Mock(side_effect=[0, elapsed])))
    report = {"reuse": False}
    if 112 - elapsed < 76:
        with pytest.raises(TimeoutError):
            batch.execute(False, report)
        run.assert_not_called()
    else:
        batch.execute(False, report)
        run.assert_called_once_with(ID, 112 - elapsed, report)


@pytest.mark.parametrize("end", [None, CREATED, (ID, "exited", 1, "now"), EXITED])
def test_unverified_delivery_has_no_retry(setup, end, capsys):
    batch.write(Path("worker.json"), [ID, batch.revision()])
    batch.inspect_worker.side_effect = [CREATED, end]
    if end == EXITED:
        batch.engine_request.side_effect = TimeoutError("private_value")
    assert batch.main() == 1
    batch.docker.assert_not_called()
    assert batch.engine_request.call_count == (1 if end == EXITED else 2)
    assert "private_value" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "responses",
    [
        [(304, b"")],
        [(500, b"private_value")],
        [(204, b""), TimeoutError("private_value")],
        [(204, b""), (404, b"private_value")],
        [(204, b""), (200, b'{"StatusCode":false}')],
        [(204, b""), (200, b'{"StatusCode":1}')],
        [(204, b""), (200, b'{"StatusCode":0,"Error":{"Message":"private_value"}}')],
    ],
)
def test_uncertain_engine_response_never_restarts(setup, capsys, responses):
    batch.write(Path("worker.json"), [ID, batch.revision()])
    batch.inspect_worker.return_value = CREATED
    batch.engine_request.side_effect = responses
    assert batch.main() == 1
    assert batch.engine_request.call_count == len(responses)
    batch.docker.assert_not_called()
    log = capsys.readouterr().out
    assert "private_value" not in log
    assert json.loads(log)["failed"] == ("start" if len(responses) == 1 else "wait")


def test_prepare_diagnostics_exclude_detail(setup, capsys):
    batch.inspect_worker.return_value = None
    batch.docker.side_effect = TimeoutExpired("private_value", 28)
    assert batch.main(prepare=True) == 1
    assert json.loads(capsys.readouterr().out) == {
        "failed": "create",
        "reason": "timeout",
        "prepare": True,
    }
    batch.engine_request.assert_not_called()


def test_configuration_change_during_create(setup):
    batch.inspect_worker.side_effect = [None, CREATED]
    batch.docker.side_effect = lambda *a, **kw: Path("worker.env").write_text("rotated")
    assert batch.main() == 1
    assert batch.docker.call_count == 1
    assert not Path("worker.json").exists()


def test_check_only_known_stopped_service():
    labels = {
        "com.docker.compose.project": "we2day",
        "com.docker.compose.service": "reminder-worker",
        "com.docker.compose.oneoff": "False",
    }
    host = {"Privileged": False, "ReadonlyRootfs": True, "RestartPolicy": {"Name": "no"}}
    state = {"Status": "exited", "Running": False, "ExitCode": 0, "StartedAt": "now"}
    config = {"Cmd": ["python", "-m", "we2day_api.reminder_worker"], "Labels": labels}
    data = {
        "Id": ID,
        "Name": "/" + batch.NAME,
        "Config": config,
        "HostConfig": host,
        "State": state,
    }
    assert batch.checked(data) == EXITED
    for obj, key, value in (
        (data, "Id", "other"),
        (labels, "com.docker.compose.oneoff", "True"),
        (config, "Cmd", ["other"]),
        (host, "Privileged", True),
        (state, "Status", "running"),
        (state, "Status", "dead"),
    ):
        old, obj[key] = obj[key], value
        with pytest.raises(RuntimeError):
            batch.checked(data)
        obj[key] = old


def test_metrics_bounded_and_best_effort(setup, monkeypatch):
    sample = {"cpu": [0] * 8, "pgmajfault": 0, "pswpin": 0, "pswpout": 0, "mem_mib": 200}
    latest = {**sample, "cpu": [10, 0, 0, 65, 5, 0, 0, 20], "pswpin": 3}
    monkeypatch.setattr(batch, "sample", lambda: latest)
    for minute in range(61):
        batch.record({"ts": minute * 60}, sample)
    assert len(list(setup.glob("minute-*.json"))) == 60
    last = json.loads(Path("minute-00.json").read_text())
    assert last["ts"] == 3600
    assert last["batch"]["iowait_pct"] == 5
    assert last["batch"]["steal_pct"] == 20
    assert last["batch"]["pswpin"] == 3
    batch.record({"ts": 3619}, sample)
    successor = json.loads(Path("minute-01.json").read_text())
    assert successor["interval_s"] == 19
    assert json.loads(Path("minute-00.json").read_text()) == last
    assert not batch.delta(latest, sample)
    monkeypatch.setattr(batch, "RUNTIME", setup / "missing")
    batch.record({"ts": 3700}, sample)


def test_metric_slots_survive_missing_proc_and_upgrade(setup):
    batch.write(setup / "last.json", [61, {"mem_mib": 320}])
    for t in (74, 85):
        batch.record({"ts": t}, None)
    assert json.loads(Path("minute-02.json").read_text()) == {"ts": 74}
    assert json.loads(Path("minute-03.json").read_text()) == {"ts": 85}
