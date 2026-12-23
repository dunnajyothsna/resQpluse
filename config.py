import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEV_SECRET_FILE = BASE_DIR / ".dev_secret"


def _load_or_create_dev_secret() -> str:
    """Persist an ephemeral local secret key across Flask reloader restarts.

    Production deployments MUST set RESQ_SECRET_KEY (or SECRET_KEY) in the environment.
    """
    env_key = os.environ.get("RESQ_SECRET_KEY") or os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    try:
        if DEV_SECRET_FILE.exists():
            existing = DEV_SECRET_FILE.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        generated = secrets.token_hex(32)
        DEV_SECRET_FILE.write_text(generated, encoding="utf-8")
        return generated
    except OSError:
        return secrets.token_hex(32)


class Config:
    """Environment-driven Flask configuration for resQ+."""

    SECRET_KEY = _load_or_create_dev_secret()
    TOKEN_MAX_AGE_SECONDS = int(os.environ.get("RESQ_TOKEN_MAX_AGE", str(60 * 60 * 12)))

    # SQLite default for local development; override with DATABASE_URL (e.g. PostgreSQL) in production.
    default_db_path = BASE_DIR / "resq.db"
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", f"sqlite:///{default_db_path.as_posix()}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Session cookie hardening
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("RESQ_COOKIE_SECURE", "false").lower() == "true"

    # CORS origins for local Vite frontend or deployed origin
    CORS_ORIGINS = [
        origin.strip()
        for origin in os.environ.get(
            "RESQ_CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174",
        ).split(",")
        if origin.strip()
    ]


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "pytest-ephemeral-secret-key-only-for-automated-tests"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SESSION_COOKIE_SECURE = False
