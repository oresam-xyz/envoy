"""Tests for the encrypted credentials store."""

import os
import pytest

from job_agent.credentials.store import CredentialsStore, CredentialsError


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_AGENT_MASTER_PASSWORD", "test-password-123")
    return CredentialsStore(store_dir=tmp_path)


def test_set_and_get(store):
    store.set("api_key", "secret-value")
    assert store.get("api_key") == "secret-value"


def test_get_missing_key_returns_none(store):
    assert store.get("nonexistent_key") is None


def test_overwrite_existing_key(store):
    store.set("key", "first")
    store.set("key", "second")
    assert store.get("key") == "second"


def test_delete_key(store):
    store.set("to_delete", "value")
    store.delete("to_delete")
    assert store.get("to_delete") is None


def test_delete_nonexistent_key_is_noop(store):
    store.delete("does_not_exist")  # should not raise


def test_multiple_keys(store):
    store.set("key_a", "alpha")
    store.set("key_b", "beta")
    assert store.get("key_a") == "alpha"
    assert store.get("key_b") == "beta"


def test_set_requires_string_value(store):
    with pytest.raises(TypeError):
        store.set("key", 12345)  # type: ignore[arg-type]


def test_missing_master_password_raises(tmp_path, monkeypatch):
    # Write a value first so the encrypted file exists, then remove the password.
    monkeypatch.setenv("JOB_AGENT_MASTER_PASSWORD", "temp-password")
    store = CredentialsStore(store_dir=tmp_path)
    store.set("key", "value")

    monkeypatch.delenv("JOB_AGENT_MASTER_PASSWORD")
    store._fernet = None  # reset cached key
    with pytest.raises(CredentialsError, match="JOB_AGENT_MASTER_PASSWORD"):
        store.get("key")


def test_wrong_password_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_AGENT_MASTER_PASSWORD", "correct-password")
    store = CredentialsStore(store_dir=tmp_path)
    store.set("key", "value")

    # Reset cached fernet so next call re-derives with wrong password
    monkeypatch.setenv("JOB_AGENT_MASTER_PASSWORD", "wrong-password")
    store._fernet = None

    with pytest.raises(CredentialsError, match="wrong master password"):
        store.get("key")


def test_data_persists_across_instances(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_AGENT_MASTER_PASSWORD", "persist-test")
    store1 = CredentialsStore(store_dir=tmp_path)
    store1.set("persistent_key", "persistent_value")

    store2 = CredentialsStore(store_dir=tmp_path)
    assert store2.get("persistent_key") == "persistent_value"
