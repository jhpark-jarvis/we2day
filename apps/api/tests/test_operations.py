import importlib.util
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "ops_monitor", Path(__file__).parents[1] / "deployment/operations/monitor.py"
)
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


def test_backup_status_boundaries_and_failed_attempt():
    now = datetime.now(UTC)
    good = {"last_success": (now - timedelta(hours=36)).isoformat(), "state": "completed"}
    assert monitor.backup_health(good, now)
    assert not monitor.backup_health(good, now + timedelta(seconds=1))
    assert not monitor.backup_health({**good, "state": "failed"}, now)
    assert not monitor.backup_health(
        {**good, "last_success": (now + timedelta(seconds=1)).isoformat()}, now
    )


def test_monitor_collects_failures_without_printing_exception_or_skipping_other_checks(
    tmp_path, monkeypatch
):
    now = datetime.now(UTC)
    backup = tmp_path / "backup.json"
    backup.write_text(json.dumps({"last_success": now.isoformat(), "state": "completed"}))
    photo = tmp_path / "photo.json"
    photo.write_text('{"status":"ok"}')
    os.utime(photo, (now.timestamp(), now.timestamp()))
    config = {
        "containers": ["web"],
        "timers": ["timer", "we2day-audit.timer"],
        "services": ["service", "we2day-audit.service"],
        "disk": str(tmp_path),
        "backup_status": str(backup),
        "domain": "fixture.invalid",
        "photo_audit": str(photo),
        "integrity_audit": str(photo),
    }
    monkeypatch.setattr(
        monitor, "command", lambda *args: (_ for _ in ()).throw(ValueError("private"))
    )
    monkeypatch.setattr(
        monitor.socket,
        "create_connection",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("secret")),
    )
    monkeypatch.setattr(monitor, "urlopen", lambda *a, **kw: SimpleNamespace(status=200))
    monkeypatch.setattr(
        monitor.shutil,
        "disk_usage",
        lambda *a: SimpleNamespace(total=100 * 1024**3, used=81 * 1024**3, free=19 * 1024**3),
    )
    result = monitor.inspect(config, now)
    assert result["status"] == "attention"
    assert not result["checks"]["web"] and not result["checks"]["disk"]
    assert result["checks"]["daily_backup"] and result["checks"]["web_response"]
    # Fresh reports must not hide a disabled audit timer or failed audit service.
    assert result["checks"]["photo_audit"] and result["checks"]["integrity_audit"]
    assert not result["checks"]["we2day-audit.timer"]
    assert not result["checks"]["we2day-audit.service"]
    assert "secret" not in json.dumps(result) and "private" not in json.dumps(result)
    monitor.write_report(tmp_path / "report.json", result)
    assert json.loads((tmp_path / "report.json").read_text()) == result
    photo.write_text('{"status":"failed"}')
    assert not monitor.inspect(config, now)["checks"]["photo_audit"]


def test_report_rejects_link(tmp_path):
    source = tmp_path / "source"
    source.write_text("keep")
    try:
        (tmp_path / "link").symlink_to(source)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        monitor.write_report(tmp_path / "link", {})
    assert source.read_text() == "keep"


def test_performance_window_ignores_stale_invalid_and_future_samples(tmp_path):
    now = datetime.now(UTC)
    for index, age in enumerate([10, 70, 130, 3600, -1, 45]):
        row = {
            "stage": "done" if index else "failed",
            "ts": now.timestamp() - age,
            "duration_ms": (index + 1) * 1000,
            "interval": {"steal_pct": index * 2, "iowait_pct": 3},
            "reason": "private",
        }
        if index == 5:
            row["interval"] = None
        (tmp_path / f"minute-{index:02d}.json").write_text(json.dumps(row))
    (tmp_path / "minute-06.json").write_text("{")
    assert monitor.minute_metrics(now, tmp_path) == {
        "samples": 4,
        "interval_samples": 3,
        "over_minute": 0,
        "max_ms": 6000,
        "start_minutes": 0,
        "start_gaps": None,
        "failed": 1,
        "latest_age_s": 10,
        "median_ms": 2500,
        "p95_ms": 6000,
        "steal_median_pct": 2,
        "iowait_median_pct": 3,
    }
    assert monitor.minute_metrics(now + timedelta(hours=2), tmp_path) == {"samples": 0}


def test_journal_timeline_keeps_failed_runs_without_record_contents(tmp_path):
    now = datetime.fromtimestamp(10000, UTC)
    base = {
        "started_at": 9900,
        "ts": 9905,
        "duration_ms": 5000,
        "stage": "done",
        "mem_mib": 311,
        "reason": "private",
        "batch": {"private": 8},
        "interval": {"steal_pct": 2.5, "iowait_pct": 4, "pswpin": 42, "pswpout": 1},
    }
    for index, row in enumerate(
        [
            base,
            dict(base, started_at=9901, interval=None, stage="failed"),
            dict(base, started_at=9902, mem_mib="private", interval={"pswpout": -5}),
            dict(base, started_at=10001, ts=10002),
            dict(base, started_at=4000, ts=4005),
        ]
    ):
        (tmp_path / f"minute-{index:02d}.json").write_text(json.dumps(row))
    timeline = []
    summary = monitor.minute_metrics(now, tmp_path, timeline=timeline)
    assert summary["samples"] == 3 and summary["failed"] == 1
    assert timeline == [
        [9900, 5000, 1, 311, 2.5, 4, 42, 1],
        [9901, 5000, 0, 311, None, None, None, None],
        [9902, 5000, 1, None, None, None, None, None],
    ]


def test_late_failure_and_missing_interval_cannot_disappear(tmp_path):
    for index, start in enumerate([60, 180, 188, 240]):
        duration = 101000 if not index else 4500
        sample = {
            "ts": start + duration // 1000,
            "started_at": start,
            "duration_ms": duration,
            "stage": "done" if index else "wait",
        }
        (tmp_path / f"minute-{index:02d}.json").write_text(json.dumps(sample))
    report = monitor.minute_metrics(datetime.fromtimestamp(255, UTC), tmp_path)
    assert report["start_minutes"] == 3 and report["start_gaps"] == 1
    assert report["failed"] == report["over_minute"] == 1
    assert report["interval_samples"] == 0 and report["steal_median_pct"] is None
    assert report["p95_ms"] == 101000


def test_unit_snapshot_matches_by_name_and_fails_closed(monkeypatch):
    calls = []

    def snapshot(*args):
        calls.append(args)
        raise monitor.subprocess.CalledProcessError(
            1,
            args,
            output="Result=success\nId=b\nActiveState=inactive\n\n"
            "Id=c\nResult=timeout\n\nActiveState=active\nId=a\n",
        )

    monkeypatch.setattr(monitor, "command", snapshot)
    assert monitor.unit_states(["a", "missing"], ["b", "c"]) == {
        "a": True,
        "missing": False,
        "b": True,
        "c": False,
    }
    assert len(calls) == 1


def test_memory_counters_optional_and_numeric_only(tmp_path):
    identity = "a" * 64
    assert monitor.memory_metrics(identity, tmp_path) == {}
    assert monitor.memory_metrics("../", tmp_path) == {}
    group = tmp_path / f"docker-{identity}.scope"
    group.mkdir()
    (group / "memory.current").write_text(str(5 << 20))
    (group / "memory.swap.current").write_text(str(2 << 20))
    (group / "memory.stat").write_text("anon 3145728\nfile 1048576\n")
    (group / "memory.events").write_text("max 12\noom_kill 0\n")
    assert monitor.memory_metrics(identity, tmp_path) == {
        "current_mib": 5,
        "swap_mib": 2,
        "anonymous_mib": 3,
        "file_mib": 1,
        "limit_hits": 12,
        "oom_kills": 0,
    }


def test_single_inspect_retains_partial_results_without_exposing_environment(monkeypatch):
    calls = []

    def partial(*args):
        calls.append(args)
        raise monitor.subprocess.CalledProcessError(
            1, args, output="/web id true false healthy\n/api id true true healthy\n"
        )

    monkeypatch.setattr(monitor, "command", partial)
    assert monitor.container_states(["web", "api", "missing"]) == {
        "web": (True, {}),
        "api": (False, {}),
    }
    assert len(calls) == 1 and "--format" in calls[0] and "Env" not in str(calls)
