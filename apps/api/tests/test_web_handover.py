import importlib.util
from pathlib import Path

import pytest

root = Path(__file__).parents[1] / "deployment"
spec = importlib.util.spec_from_file_location("handover", root / "operations/web_handover.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
original = (root / "nginx.https.example.conf").read_bytes()
marker = "ff" * 8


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
