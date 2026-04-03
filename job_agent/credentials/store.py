"""
Encrypted credentials store.

Secrets are stored in an encrypted JSON file using Fernet symmetric encryption.
The encryption key is derived from a master password via PBKDF2-HMAC-SHA256.

Setup:
    export JOB_AGENT_MASTER_PASSWORD="your-strong-password"

Storage locations (default):
    ~/.job-agent/credentials.salt   — random 16-byte salt (generated once)
    ~/.job-agent/credentials.enc    — Fernet-encrypted JSON blob

Usage:
    from job_agent.credentials.store import CredentialsStore

    store = CredentialsStore()
    store.set("greenhouse_api_key", "sk-...")
    key = store.get("greenhouse_api_key")   # returns str or None
    store.delete("greenhouse_api_key")

Adding new credentials:
    Simply call store.set("your_service_name", "secret_value").
    Key names are arbitrary strings — use a consistent convention such as
    "<service>_<credential_type>" (e.g., "gmail_oauth_token", "lever_api_key").
    The store has no knowledge of which services exist; it is a generic key-value map.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_DEFAULT_DIR = Path.home() / ".job-agent"
_SALT_FILE = "credentials.salt"
_ENC_FILE = "credentials.enc"
_ITERATIONS = 480_000


class CredentialsError(Exception):
    pass


class CredentialsStore:
    """Encrypted key-value store for agent secrets."""

    def __init__(self, store_dir: Path | None = None) -> None:
        self._dir = Path(store_dir) if store_dir else _DEFAULT_DIR
        self._dir.mkdir(parents=True, exist_ok=True)
        self._salt_path = self._dir / _SALT_FILE
        self._enc_path = self._dir / _ENC_FILE
        self._fernet: Fernet | None = None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def get(self, key: str) -> str | None:
        """Return the stored value for *key*, or None if not found."""
        data = self._load()
        return data.get(key)

    def set(self, key: str, value: str) -> None:
        """Store *value* under *key*, overwriting any existing entry."""
        if not isinstance(value, str):
            raise TypeError(f"value must be str, got {type(value).__name__}")
        data = self._load()
        data[key] = value
        self._save(data)

    def delete(self, key: str) -> None:
        """Remove *key* from the store. No-op if the key does not exist."""
        data = self._load()
        data.pop(key, None)
        self._save(data)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _fernet_instance(self) -> Fernet:
        if self._fernet is not None:
            return self._fernet

        password = os.environ.get("JOB_AGENT_MASTER_PASSWORD")
        if not password:
            raise CredentialsError(
                "JOB_AGENT_MASTER_PASSWORD environment variable is not set. "
                "Set it before using the credentials store."
            )

        salt = self._get_or_create_salt()
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=_ITERATIONS,
        )
        key = base64.urlsafe_b64encode(kdf.derive(password.encode()))
        self._fernet = Fernet(key)
        return self._fernet

    def _get_or_create_salt(self) -> bytes:
        if self._salt_path.exists():
            return self._salt_path.read_bytes()
        salt = os.urandom(16)
        self._salt_path.write_bytes(salt)
        # Restrict permissions: owner read-only
        self._salt_path.chmod(0o600)
        return salt

    def _load(self) -> dict[str, str]:
        if not self._enc_path.exists():
            return {}
        fernet = self._fernet_instance()
        try:
            decrypted = fernet.decrypt(self._enc_path.read_bytes())
        except InvalidToken as exc:
            raise CredentialsError(
                "Failed to decrypt credentials — wrong master password?"
            ) from exc
        return json.loads(decrypted)

    def _save(self, data: dict[str, str]) -> None:
        fernet = self._fernet_instance()
        encrypted = fernet.encrypt(json.dumps(data).encode())
        self._enc_path.write_bytes(encrypted)
        self._enc_path.chmod(0o600)
