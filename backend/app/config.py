"""Application configuration and paths.

All settings can be overridden with environment variables. Secrets are never
committed: the session signing key is generated once and stored outside the
repository (data/secret.key) with restrictive permissions when missing.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = BASE_DIR / "backend"


def _resolve_data_dir() -> Path:
    """Resolve AGROVA_DATA_DIR, including MSYS/Git-Bash /c/... paths on Windows.

    Without this, Path('/c/Users/...') on Windows becomes C:\\c\\Users\\... and
    writes the database/logs outside the intended folder.
    """
    raw = os.environ.get("AGROVA_DATA_DIR", str(BASE_DIR / "data"))
    if os.name == "nt" and raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
        drive = raw[1].upper()
        raw = f"{drive}:/{raw[3:].lstrip('/')}"
    return Path(raw)


DATA_DIR = _resolve_data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)


class Settings:
    app_name = "AGROVA"
    environment = os.environ.get("AGROVA_ENV", "development")
    database_url = os.environ.get(
        "AGROVA_DATABASE_URL", f"sqlite:///{DATA_DIR / 'agrova.db'}"
    )

    # Session tokens are signed with the key in data/secret.key (never a
    # default value committed to source control).
    secret_key_file = DATA_DIR / "secret.key"

    access_token_minutes = int(os.environ.get("AGROVA_TOKEN_MINUTES", "720"))
    cors_origins = [
        o.strip()
        for o in os.environ.get(
            "AGROVA_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(",")
        if o.strip()
    ]

    # Weather provider (Open-Meteo is free, no API key required).
    open_meteo_url = os.environ.get(
        "AGROVA_OPEN_METEO_URL", "https://api.open-meteo.com/v1/forecast"
    )
    weather_cache_minutes = int(os.environ.get("AGROVA_WEATHER_CACHE_MINUTES", "15"))
    weather_timeout_seconds = float(os.environ.get("AGROVA_WEATHER_TIMEOUT", "10"))

    # Satellite ingestion. No satellite product is downloaded automatically.
    # rasterio is optional: GeoTIFF ingestion needs it, index maths is pure numpy.
    satellite_rasterio_available = False  # patched at import in satellite.py
    satellite_storage_dir = DATA_DIR / "satellite"
    satellite_preview_dir = DATA_DIR / "previews"
    satellite_storage_dir.mkdir(parents=True, exist_ok=True)
    satellite_preview_dir.mkdir(parents=True, exist_ok=True)

    # Seed a clearly-labelled demo farm so the platform can be explored. Set
    # AGROVA_SEED_DEMO=0 to disable.
    seed_demo = os.environ.get("AGROVA_SEED_DEMO", "1") == "1"

    max_upload_bytes = int(os.environ.get("AGROVA_MAX_UPLOAD_MB", "25")) * 1024 * 1024

    # Production scheduling: automatic backups and retention. Default on so a
    # deployed instance does not rely on manual cron; set to 0 for tests/one-shots.
    backup_enabled = os.environ.get("AGROVA_BACKUP_ENABLED", "1") == "1"
    backup_interval_hours = float(os.environ.get("AGROVA_BACKUP_INTERVAL_HOURS", "24"))
    backup_retain_backups = int(os.environ.get("AGROVA_BACKUP_RETAIN_BACKUPS", "14"))
    backup_retain_days = int(os.environ.get("AGROVA_BACKUP_RETAIN_DAYS", "30"))
    backup_dir = DATA_DIR / "backups"
    backup_offsite_url = os.environ.get("AGROVA_BACKUP_OFFSITE_URL", "")
    backup_offsite_token = os.environ.get("AGROVA_BACKUP_OFFSITE_TOKEN", "")
    log_retention_days = int(os.environ.get("AGROVA_LOG_RETENTION_DAYS", "30"))
    preview_retention_days = int(os.environ.get("AGROVA_PREVIEW_RETENTION_DAYS", "30"))
    auth_token_retention_days = int(os.environ.get("AGROVA_AUTH_TOKEN_RETENTION_DAYS", "7"))

    # Shared rate limiting is backed by the rate_limit_buckets table so all
    # workers/processes see the same counters. Memory is only a failure fallback.
    rate_limit_per_minute = int(os.environ.get("AGROVA_RATE_LIMIT_PER_MINUTE", "600"))
    login_rate_limit_per_minute = int(os.environ.get("AGROVA_LOGIN_RATE_PER_MINUTE", "60"))

    # Account security / email. SMTP is optional in development (files are written
    # under data/mail); production should set SMTP_* and disable dev token echoes.
    mail_dir = DATA_DIR / "mail"
    smtp_host = os.environ.get("AGROVA_SMTP_HOST", "")
    smtp_port = int(os.environ.get("AGROVA_SMTP_PORT", "587"))
    smtp_user = os.environ.get("AGROVA_SMTP_USER", "")
    smtp_password = os.environ.get("AGROVA_SMTP_PASSWORD", "")
    smtp_from = os.environ.get("AGROVA_SMTP_FROM", "no-reply@agrova.local")
    smtp_from_name = os.environ.get("AGROVA_SMTP_FROM_NAME", "AGROVA")
    smtp_starttls = os.environ.get("AGROVA_SMTP_STARTTLS", "1") == "1"
    app_url = os.environ.get("AGROVA_APP_URL", "http://127.0.0.1:8000").rstrip("/")
    # Development convenience: return the reset/verification link in the API.
    # Must be 0 in production; SMTP delivery is then required.
    dev_show_reset_tokens = (
        os.environ.get(
            "AGROVA_DEV_SHOW_RESET_TOKENS",
            "1" if os.environ.get("AGROVA_ENV", "development") == "development" else "0",
        ) == "1"
    )
    require_email_verification = os.environ.get("AGROVA_REQUIRE_EMAIL_VERIFICATION", "0") == "1"
    password_reset_ttl_minutes = int(os.environ.get("AGROVA_PASSWORD_RESET_TTL_MINUTES", "60"))
    email_verification_ttl_hours = int(os.environ.get("AGROVA_EMAIL_VERIFICATION_TTL_HOURS", "24"))

    # Optional error monitoring. When SENTRY_DSN is set and sentry-sdk is
    # installed, exceptions are captured; structured logs remain the baseline.
    sentry_dsn = os.environ.get("SENTRY_DSN", "")
    sentry_environment = os.environ.get("AGROVA_ENV", "development")
    mfa_issuer = os.environ.get("AGROVA_MFA_ISSUER", "AGROVA")


settings = Settings()


def validate_production_config() -> None:
    """Fail fast when production would ship a demo login or silently drop mail.

    Call this before creating users/seeding data in the lifespan.
    """
    if settings.environment != "production":
        return
    problems: list[str] = []
    if settings.seed_demo:
        problems.append("AGROVA_SEED_DEMO must be 0 in production")
    if settings.dev_show_reset_tokens:
        problems.append("AGROVA_DEV_SHOW_RESET_TOKENS must be 0 in production")
    if not settings.smtp_host:
        problems.append("AGROVA_SMTP_HOST is required in production for verification/reset mail")
    insecure_origins = [o for o in settings.cors_origins if "localhost" in o or "127.0.0.1" in o]
    if insecure_origins:
        problems.append("AGROVA_CORS_ORIGINS must not contain localhost/127.0.0.1 in production")
    if "*" in settings.cors_origins:
        problems.append("AGROVA_CORS_ORIGINS must not be '*' with credentials enabled in production")
    if problems:
        raise RuntimeError("Unsafe production configuration: " + "; ".join(problems))
settings.mail_dir.mkdir(parents=True, exist_ok=True)
settings.backup_dir.mkdir(parents=True, exist_ok=True)