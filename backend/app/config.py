import os
import re
from dotenv import load_dotenv

load_dotenv()

DEFAULT_REDIRECT = "http://localhost:8000/api/facebook/callback"
DEFAULT_SCOPES = ",".join([
    "public_profile",
    "pages_show_list",
    "pages_read_engagement",
    "pages_read_user_content",
    "pages_manage_metadata",
    "pages_messaging",
])


def _graph_version(value: str | None) -> str:
    """Graph API version must look like v21.0 (a token pasted here is ignored)."""
    value = (value or "").strip()
    return value if re.fullmatch(r"v\d+\.\d+", value) else "v21.0"


def _redirect_uri(value: str | None) -> str:
    value = (value or "").strip()
    if not value or "YOUR-DOMAIN" in value.upper():
        return DEFAULT_REDIRECT
    return value


class Settings:
    APP_NAME = os.getenv("APP_NAME", "Live Comment Tracker")
    DATABASE_URL = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://postgres:YOUR_PASSWORD@localhost:5432/live_comment_tracker",
    )
    FRONTEND_DIR = os.getenv("FRONTEND_DIR", "../frontend")

    META_APP_ID = os.getenv("META_APP_ID", "").strip()
    META_APP_SECRET = os.getenv("META_APP_SECRET", "").strip()
    META_REDIRECT_URI = _redirect_uri(os.getenv("META_REDIRECT_URI"))
    META_GRAPH_API_VERSION = _graph_version(os.getenv("META_GRAPH_API_VERSION"))
    META_SCOPES = os.getenv("META_SCOPES", DEFAULT_SCOPES).replace(" ", "")

    # Seconds between automatic comment syncs for active live sessions.
    SYNC_INTERVAL = max(3, int(os.getenv("SYNC_INTERVAL", "8") or 8))

    @property
    def facebook_configured(self) -> bool:
        return bool(self.META_APP_ID and self.META_APP_SECRET)


settings = Settings()
