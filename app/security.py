"""Password hashing and signed session cookies (standard library only)."""
import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path


def secret_key():
    """Signing key: SECRET_KEY if set, else one generated next to the database.

    Blue and green containers share the data volume, so they share the key and a
    deploy does not sign users out.
    """
    configured = os.environ.get("SECRET_KEY")
    if configured:
        return configured
    path = Path(os.environ.get("DB_PATH", "helpdesk.db")).resolve().parent / ".secret_key"
    try:
        if path.exists():
            return path.read_text().strip()
        key = secrets.token_hex(32)
        path.write_text(key)
        return key
    except OSError:
        return "dev-only-secret-change-me"


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${digest}"


def verify_password(password, stored):
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(hash_password(password, salt), stored)


def _signature(value):
    return hmac.new(secret_key().encode(), value.encode(), hashlib.sha256).hexdigest()


def sign(value):
    encoded = base64.urlsafe_b64encode(value.encode()).decode()
    return f"{encoded}.{_signature(value)}"


def unsign(token):
    """Return the signed value, or None if the token is malformed or tampered with."""
    try:
        encoded, signature = token.rsplit(".", 1)
        value = base64.urlsafe_b64decode(encoded.encode()).decode()
    except Exception:
        return None
    return value if hmac.compare_digest(signature, _signature(value)) else None
