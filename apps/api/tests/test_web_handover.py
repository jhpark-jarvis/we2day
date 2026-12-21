import importlib.util
import sys
from pathlib import Path

import pytest

root = Path(__file__).parents[1] / "deployment"
spec = importlib.util.spec_from_file_location("handover", root / "operations/web_handover.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
original = (root / "nginx.https.example.conf").read_bytes()
marker = "ff" * 8


@pytest.mark.skipif(sys.platform != "linux", reason="Linux VM advisory lock")
def test_reservation_prevents_overlapping_readers_and_releases_after_failure(tmp_path):
    path = tmp_path / "deployment.lock"
    with pytest.raises(RuntimeError), bridge.reserve_host(path):
        with pytest.raises(BlockingIOError):
            bridge.reserve_host(path)
        raise RuntimeError("interrupted")
    with bridge.reserve_host(path):
        assert path.stat().st_size == 0
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        bridge.reserve_host(link)


def test_check_uses_kernel_counters_and_fails_closed(tmp_path):
    assert bridge.host_sample(tmp_path) is None
    pressure = tmp_path / "pressure"
    pressure.mkdir()
    for file in ("cpu", "io", "memory"):
        (pressure / file).write_text("some avg10=0.33\nfull avg10=0.20\n")
    (tmp_path / "meminfo").write_text("MemAvailable: 330000 kB\n")
    (tmp_path / "vmstat").write_text("pswpin 210\npgmajfault 770\n")
    good = bridge.host_sample(tmp_path)
    assert bridge.has_capacity(good) and good["swap_in"] == 210
    for key, value in [
        ("cpu_some", 30),
        ("io_some", 25),
        ("io_full", 10),
        ("memory_full", 5),
        ("available_mib", 254),
        ("major_faults", -1),
        ("io_full", float("nan")),
    ]:
        assert not bridge.has_capacity({**good, key: value})
    (tmp_path / "vmstat").write_text("pswpin 50")
    assert not bridge.has_capacity(bridge.host_sample(tmp_path))


@pytest.mark.parametrize("field,burst", [("swap_in", 384), ("major_faults", 750)])
def test_need_two_quiet_intervals_after_burst(monkeypatch, field, burst):
    now = [0]
    monkeypatch.setattr(bridge.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(bridge.time, "sleep", lambda n: now.__setitem__(0, now[0] + n))
    base = dict(
        available_mib=380,
        memory_full=0,
        io_full=0,
        io_some=0,
        cpu_some=0,
        swap_in=0,
        major_faults=0,
    )
    high = {**base, field: burst}
    sequence = iter([base, base, high, high, high, high])
    assert (
        bridge.await_preflight(sample=lambda: next(sequence), eligible=lambda: now[0] > 12) == high
    )
    assert now[0] == 15
    with pytest.raises(TimeoutError):
        bridge.await_preflight(sample=lambda: None, timeout=5)
    assert now[0] == 20


def test_slow_first_request_is_not_masked_by_a_retry(monkeypatch):
    stamps = iter([0, 3, 4, 4.1, 5, 5.2])
    monkeypatch.setattr(bridge.time, "monotonic", lambda: next(stamps))
    paths = []

    def probe(path):
        paths.append(path)
        return 200, None

    with pytest.raises(RuntimeError):
        bridge.check_web(probe)
    assert paths == ["/"]
    assert bridge.check_web(probe) == {"/": 100, "/login": 200}


@pytest.mark.parametrize("result", [(0, None), (503, None), (200, "fallback")])
def test_bad_primary_defers_preparation(result):
    with pytest.raises(RuntimeError):
        bridge.check_web(lambda _: result)


def test_only_reviewed_upstream_and_loopback():
    result = bridge.standby_config(original, 3211, marker)
    assert b"server 127.0.0.1:3211;" in result
    assert b"server 127.0.0.1:3200 backup;" in result
    assert b"proxy_next_upstream error;" in result
    assert b"non_idempotent" not in result
    assert b"map $upstream_addr" in result
    for value in [80, 3200, 65536, "3201;"]:
        with pytest.raises(ValueError):
            bridge.standby_config(original, value, marker)
    for data in [b"", original * 2, original + b"\nadd_header Test value;"]:
        with pytest.raises(ValueError):
            bridge.standby_config(data, 3211, marker)


class Fixture:
    file = original
    active = original
    alive = False
    healthy = True
    fallback = False
    drains = 0

    def start(self):
        self.alive = True
        return 3211

    def check(self):
        assert self.alive

    def stop(self):
        assert self.active == original
        self.alive = False

    def read(self):
        return self.file

    def install(self, expected, content):
        assert self.file == expected
        self.file = content

    def reload(self):
        self.active = self.file
        return self.drained

    def drained(self):
        self.drains += 1
        return self.drains % 2 == 0

    def probe(self):
        if self.active == original:
            return 200, None
        return 200, "fallback" if self.fallback else marker

    def primary_ready(self):
        return self.healthy


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr("secrets.token_hex", lambda n: marker)
    monkeypatch.setattr(bridge.time, "sleep", lambda n: None)
    clock = iter(range(1000))
    monkeypatch.setattr(bridge.time, "monotonic", lambda: next(clock))
    return Fixture()


def test_drains_both_generations_before_cleanup(host):
    with bridge.handover(host, host):
        assert host.file == original and host.active != original and host.alive
        assert host.drains == 2
    assert host.drains == 4 and not host.alive


def test_fallback_cannot_pass_standby_gate(host):
    host.fallback = True
    with pytest.raises(TimeoutError), bridge.handover(host, host, timeout=6):
        pytest.fail("must not rotate")
    assert host.file == original and not host.alive


def test_rollback_releases_only_after_recovery(host):
    with pytest.raises(ValueError), bridge.handover(host, host):
        raise ValueError("rolled back")
    assert not host.alive
    with pytest.raises(RuntimeError, match="keep standby"), bridge.handover(host, host):
        host.healthy = False
    assert host.alive and host.active != original and host.file == original
