"""
Encrypted storage format for social account tokens.

Tokens are encrypted with Fernet (AES + HMAC) before they are written to SQLite. The key lives in
SOCIAL_TOKEN_KEY in .env; it is generated on first use. This protects copies and backups of the
database, not a reader who can open both the database and .env.
"""
import os
import json
import logging
from typing import Any, Dict

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

KEY_ENV = "SOCIAL_TOKEN_KEY"


class TokenStoreError(RuntimeError):
    """Stored tokens could not be read (wrong or lost key, damaged data)."""


def _fernet() -> Fernet:
    key = os.getenv(KEY_ENV, "").strip()
    if not key:
        key = Fernet.generate_key().decode()
        env_path = os.path.join(os.getcwd(), ".env")
        needs_newline = False
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                content = f.read()
            needs_newline = bool(content) and not content.endswith("\n")
        with open(env_path, "a", encoding="utf-8") as f:
            f.write(("\n" if needs_newline else "") + f"{KEY_ENV}={key}\n")
        os.chmod(env_path, 0o600)
        os.environ[KEY_ENV] = key
        logger.info(f"Generated {KEY_ENV} and saved it to .env (file is now readable by the owner only).")
    try:
        return Fernet(key)
    except Exception:
        raise TokenStoreError(f"{KEY_ENV} in .env is not a valid key.")


def encrypt_tokens(tokens: Dict[str, Any]) -> str:
    return _fernet().encrypt(json.dumps(tokens).encode()).decode()


def decrypt_tokens(blob: str) -> Dict[str, Any]:
    try:
        return json.loads(_fernet().decrypt((blob or "").encode()))
    except (InvalidToken, ValueError):
        raise TokenStoreError("Stored tokens could not be decrypted. Reconnect the account.")
