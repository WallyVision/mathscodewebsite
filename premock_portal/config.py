"""Application configuration.

Every value can be overridden with an environment variable so the same code
runs locally and on Railway. Point DATA_DIR at the mounted Railway volume
(e.g. /app/data) so the SQLite file, the secret key and an uploaded logo
survive redeploys.
"""
import os
import secrets
import time
from datetime import timedelta

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))


def _load_secret_key():
    """Use SECRET_KEY if set, otherwise create one and keep it in DATA_DIR.

    Persisting it means sessions survive restarts even when the operator
    forgot to set the variable.
    """
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, ".secret_key")
    # Several gunicorn workers start at once: only the one that creates the
    # file writes a key; the others wait for it, so all share one key.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        for _ in range(100):
            with open(path, encoding="utf-8") as fh:
                key = fh.read().strip()
            if key:
                return key
            time.sleep(0.05)
        raise RuntimeError(f"{path} exists but is empty; delete it or set SECRET_KEY")
    key = secrets.token_hex(32)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key)
    return key


class Config:
    BASE_DIR = BASE_DIR
    DATA_DIR = DATA_DIR
    DATABASE_PATH = os.environ.get("DATABASE_PATH") or os.path.join(DATA_DIR, "premock.db")
    SECRET_KEY = _load_secret_key()

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # Railway serves over HTTPS, so secure cookies are on unless disabled.
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "1" if os.environ.get("RAILWAY_ENVIRONMENT") else "0") == "1"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=int(os.environ.get("SESSION_HOURS", "8")))
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024  # 2 MB uploads (logo, CSV)

    # First Vice Principal account, created only when the users table is empty.
    INITIAL_VP_USERNAME = os.environ.get("INITIAL_VP_USERNAME", "vp")
    INITIAL_VP_PASSWORD = os.environ.get("INITIAL_VP_PASSWORD", "ChangeMe!2026")
    INITIAL_VP_NAME = os.environ.get("INITIAL_VP_NAME", "Vice Principal")

    STATIC_LOGO = os.path.join(BASE_DIR, "static", "logo.png")
    UPLOADED_LOGO = os.path.join(DATA_DIR, "logo.png")
