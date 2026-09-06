"""Fixtures for the service tests. No Pi, no network — FakeFppAdapter throughout.

The adapter tests in test_adapter.py bring their own fixtures; these are only
for test_service.py.
"""
import pytest
from fastapi.testclient import TestClient

from fppctl.fpp import from_catalog
from fppctl.service import Config, create_app

SHOW = {
    "Evening Loop": [
        ("Wizards in Winter.fseq", "Wizards in Winter", "02:57"),
        ("Carol of the Bells.fseq", "Carol of the Bells", "02:11"),
        ("Zero.fseq", "Zero", "03:44"),
    ],
    "New Year Countdown": [
        ("Auld Lang Syne.fseq", "Auld Lang Syne", "02:30"),
        ("Firework.fseq", "Firework", "03:48"),
    ],
}
PLAYLIST = "Evening Loop"


@pytest.fixture
def fake():
    a = from_catalog(SHOW)
    a.start_at_item(PLAYLIST, 1)
    return a


@pytest.fixture
def state_dir(tmp_path):
    return tmp_path


@pytest.fixture
def config(state_dir):
    # status_ttl 0 so every test read is fresh; switch_gap 0 so playlist
    # switches don't sleep.
    return Config(config_path=state_dir / "config.json",
                  secret_path=state_dir / "secret",
                  status_ttl_seconds=0.0, switch_gap_seconds=0.0)


@pytest.fixture
def client(config, fake):
    return TestClient(create_app(config, adapter=fake))


@pytest.fixture
def auth_config(state_dir):
    return Config(admin_token="s3kret",
                  config_path=state_dir / "config.json",
                  secret_path=state_dir / "secret",
                  status_ttl_seconds=0.0, switch_gap_seconds=0.0)


@pytest.fixture
def auth_client(auth_config, fake):
    """Logged in: the token is set and the client already holds the cookie."""
    c = TestClient(create_app(auth_config, adapter=fake))
    c.post("/api/login", json={"token": "s3kret"})
    return c
