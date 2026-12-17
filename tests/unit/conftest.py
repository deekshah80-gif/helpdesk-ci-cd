import pytest


@pytest.fixture(autouse=True)
def _test_secret(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "unit-test-secret")
