import os

import pytest

from agent import BIND_ENV_VAR, LOCAL_HOST, load_bind


def test_load_bind_defaults_to_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BIND_ENV_VAR, raising=False)
    assert load_bind() == LOCAL_HOST


def test_load_bind_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BIND_ENV_VAR, "0.0.0.0")
    assert load_bind() == "0.0.0.0"


def test_load_bind_ignores_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BIND_ENV_VAR, "   ")
    assert load_bind() == LOCAL_HOST
