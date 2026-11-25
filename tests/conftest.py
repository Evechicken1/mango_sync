import os

import pytest


@pytest.fixture(autouse=True)
def own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("MANGO_SYNC_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("MANGO_SYNC_CONFIG", str(tmp_path / "config"))


@pytest.fixture
def old_file(tmp_path):
    """old_file(rel, data) writes a file that is old enough not to be 'busy'."""
    def make(rel, data=b"hello"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (1_700_000_000, 1_700_000_000))
        return p
    return make
