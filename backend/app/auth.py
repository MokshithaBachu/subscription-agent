"""Password hashing (PBKDF2) and signed expiring bearer tokens (HMAC-SHA256). Standard library only."""
import base64
import hashlib
import hmac
import os
import secrets
import time

from . import db

TOKEN_TTL = 12 * 3600


def _secret() -> bytes:
    env = os.environ.get("SUBAGENT_SECRET")
    if env:
        return env.encode()
    p = db.data_dir() / "secret.key"
    if not p.exists():
        p.write_text(secrets.token_hex(32))
    return p.read_text().strip().encode()


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    return salt.hex() + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000).hex()


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()
        return hmac.compare_digest(calc, h)
    except ValueError:
        return False


def make_token(user_id: int) -> str:
    body = f"{user_id}:{int(time.time()) + TOKEN_TTL}".encode()
    sig = hmac.new(_secret(), body, hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(body).decode() + "." + sig


def read_token(token: str):
    try:
        b64, sig = token.split(".")
        body = base64.urlsafe_b64decode(b64.encode())
        if not hmac.compare_digest(hmac.new(_secret(), body, hashlib.sha256).hexdigest(), sig):
            return None
        uid, exp = body.decode().split(":")
        return int(uid) if int(exp) >= time.time() else None
    except Exception:
        return None
