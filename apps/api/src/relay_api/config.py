"""Settings from environment variables (and the repo's .env during local development)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]


def _load_dotenv() -> None:
    env = REPO_ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    storage_dir: Path
    base_url: str
    cookie_secure: bool
    max_upload_bytes: int
    session_days: int
    access_token_days: int
    invite_hours: int
    storage_backend: str = "local"
    s3_bucket: str = ""
    s3_endpoint: str = ""
    s3_region: str = ""
    s3_prefix: str = ""
    cleanup_minutes: int = 60
    rate_limits: bool = True
    trust_proxy: bool = False
    project_quota_bytes: int = 2048 * 1024 * 1024
    max_projects_per_user: int = 50
    log_format: str = "text"
    admin_token: str = ""
    signup: str = "open"  # or "invite"
    file_hosts: tuple[str, ...] = ("oaiusercontent.com", "openai.com")  # where AI apps keep files they hand over
    reader: str = "process"  # or "inline": read uploaded files inside the app, without the protection
    mail: str = "off"  # or "file" (a stand-in), or "smtp"
    mail_from: str = "Relay <relay@localhost>"
    mail_dir: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = field(default="", repr=False)


def _signup_mode() -> str:
    mode = os.environ.get("RELAY_SIGNUP", "open").strip().lower()
    if mode not in ("open", "invite"):  # a typo must not quietly leave sign-up open
        raise ValueError("RELAY_SIGNUP must be 'open' or 'invite'.")
    return mode


def _mail_mode() -> str:
    mode = os.environ.get("RELAY_MAIL", "off").strip().lower()
    if mode not in ("off", "file", "smtp"):
        raise ValueError("RELAY_MAIL must be 'off', 'file' or 'smtp'.")
    if mode == "smtp" and not (os.environ.get("RELAY_SMTP_HOST") and os.environ.get("RELAY_MAIL_FROM")):
        raise ValueError("RELAY_MAIL=smtp needs RELAY_SMTP_HOST and RELAY_MAIL_FROM.")
    return mode


def load_settings() -> Settings:
    _load_dotenv()
    return Settings(
        database_url=os.environ.get("RELAY_DATABASE_URL", "postgresql+psycopg://relay:relay@127.0.0.1:5432/relay"),
        storage_dir=Path(os.environ.get("RELAY_STORAGE_DIR", str(REPO_ROOT / "var" / "storage"))),
        base_url=os.environ.get("RELAY_BASE_URL", "http://127.0.0.1:8000").rstrip("/"),
        cookie_secure=os.environ.get("RELAY_COOKIE_SECURE", "false").lower() == "true",
        max_upload_bytes=int(os.environ.get("RELAY_MAX_UPLOAD_MB", "20")) * 1024 * 1024,
        session_days=int(os.environ.get("RELAY_SESSION_DAYS", "14")),
        access_token_days=int(os.environ.get("RELAY_ACCESS_TOKEN_DAYS", "30")),
        invite_hours=int(os.environ.get("RELAY_INVITE_HOURS", "72")),
        storage_backend=os.environ.get("RELAY_STORAGE", "local").strip().lower(),
        s3_bucket=os.environ.get("RELAY_S3_BUCKET", ""),
        s3_endpoint=os.environ.get("RELAY_S3_ENDPOINT", ""),
        s3_region=os.environ.get("RELAY_S3_REGION", ""),
        s3_prefix=os.environ.get("RELAY_S3_PREFIX", ""),
        cleanup_minutes=int(os.environ.get("RELAY_CLEANUP_MINUTES", "60")),
        rate_limits=os.environ.get("RELAY_RATE_LIMITS", "true").lower() != "false",
        trust_proxy=os.environ.get("RELAY_TRUST_PROXY", "false").lower() == "true",
        project_quota_bytes=int(os.environ.get("RELAY_PROJECT_QUOTA_MB", "2048")) * 1024 * 1024,
        max_projects_per_user=int(os.environ.get("RELAY_MAX_PROJECTS_PER_USER", "50")),
        log_format=os.environ.get("RELAY_LOG_FORMAT", "text").strip().lower(),
        signup=_signup_mode(),
        file_hosts=tuple(h.strip().lower().lstrip(".") for h in os.environ.get("RELAY_FILE_HOSTS", "oaiusercontent.com,openai.com").split(",") if h.strip()),
        reader=os.environ.get("RELAY_READER", "process").strip().lower(),
        mail=_mail_mode(),
        mail_from=os.environ.get("RELAY_MAIL_FROM", "Relay <relay@localhost>"),
        mail_dir=os.environ.get("RELAY_MAIL_DIR", str(REPO_ROOT / "var" / "mail")),
        smtp_host=os.environ.get("RELAY_SMTP_HOST", ""),
        smtp_port=int(os.environ.get("RELAY_SMTP_PORT", "587")),
        smtp_user=os.environ.get("RELAY_SMTP_USER", ""),
        smtp_password=os.environ.get("RELAY_SMTP_PASSWORD", ""),
        admin_token=os.environ.get("RELAY_ADMIN_TOKEN", ""),
    )
