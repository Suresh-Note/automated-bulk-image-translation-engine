"""Settings for the local API and translation worker."""

from dataclasses import dataclass, field
from math import isfinite
from os import getenv
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv

from backend.utils import target_language_code


PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path = PROJECT_ROOT / "data"
    backend_port: int = 8000
    default_target: str = "en"
    max_batch_size: int = 100
    timeout_seconds: float = 90
    max_attempts: int = 3
    retry_delay_seconds: float = 5
    headless: bool = False
    debug: bool = True
    chrome_cdp: bool = False
    auth_mode: str = "local"
    supabase_url: str = ""
    require_mfa: bool = False
    admin_user_id: str = ""
    supabase_secret_key: str = field(default="", repr=False)
    supabase_publishable_key: str = field(default="", repr=False)
    self_registration: bool = True
    member_capacity: int = 50
    default_monthly_quota: int = 1000
    retention_days: int = 30
    browser_engine: str = "firefox"

    def __post_init__(self) -> None:
        if self.browser_engine not in {"firefox", "chromium"}:
            raise ValueError("TRANSLATION_BROWSER must be firefox or chromium.")
        if not 1 <= self.backend_port <= 65535:
            raise ValueError("BACKEND_PORT must be between 1 and 65535.")
        if not 1 <= self.max_batch_size <= 100:
            raise ValueError("MAX_BATCH_SIZE must be between 1 and 100.")
        if not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("TRANSLATION_TIMEOUT_SECONDS must be positive.")
        if self.max_attempts < 1:
            raise ValueError("TRANSLATION_MAX_ATTEMPTS must be at least 1.")
        if not isfinite(self.retry_delay_seconds) or self.retry_delay_seconds < 0:
            raise ValueError("TRANSLATION_RETRY_DELAY_SECONDS must be zero or positive.")
        if self.auth_mode not in {"supabase", "local"}:
            raise ValueError("AUTH_MODE must be supabase or local.")
        if not 1 <= self.member_capacity <= 10000 or not 1 <= self.default_monthly_quota <= 1000000 or self.retention_days < 1:
            raise ValueError("Check the member capacity, monthly quota, and retention settings.")
        if self.admin_user_id:
            object.__setattr__(self, "admin_user_id", str(UUID(self.admin_user_id)))
        object.__setattr__(self, "data_dir", (PROJECT_ROOT / self.data_dir).resolve())
        object.__setattr__(self, "default_target", target_language_code(self.default_target))

    @property
    def state_dir(self) -> Path:
        return self.data_dir.parent / ".local" / "translation-state" / self.data_dir.name

    def artifact_path(self, stored_path: str) -> Path:
        path = Path(stored_path)
        root = self.state_dir if path.parts[0] == "review" else self.data_dir
        return root / path

    def input_directory(self, owner: str) -> Path:
        return self.state_dir / "users" / owner / "input" if owner else self.data_dir / "input"

    @classmethod
    def from_environment(cls) -> "Settings":
        def flag(name: str, default: str) -> bool:
            value = getenv(name, default).strip().lower()
            if value not in {"true", "false"}:
                raise ValueError(f"{name} must be true or false.")
            return value == "true"

        return cls(
            data_dir=Path(getenv("DATA_DIR", "data")),
            backend_port=int(getenv("BACKEND_PORT", "8000")),
            default_target=getenv("DEFAULT_TARGET_LANGUAGE", "en"),
            max_batch_size=int(getenv("MAX_BATCH_SIZE", "100")),
            timeout_seconds=float(getenv("TRANSLATION_TIMEOUT_SECONDS", "90")),
            max_attempts=int(getenv("TRANSLATION_MAX_ATTEMPTS", "3")),
            retry_delay_seconds=float(getenv("TRANSLATION_RETRY_DELAY_SECONDS", "5")),
            headless=flag("TRANSLATION_HEADLESS", "false"),
            browser_engine=getenv("TRANSLATION_BROWSER", "firefox").strip().lower(),
            debug=flag("TRANSLATION_DEBUG", "true"),
            chrome_cdp=flag("TRANSLATION_CHROME_CDP", "false"),
            auth_mode=getenv("AUTH_MODE", "supabase"),
            supabase_url=getenv("SUPABASE_URL", "").strip().rstrip("/"),
            require_mfa=flag("AUTH_REQUIRE_MFA", "false"),
            admin_user_id=getenv("AUTH_ADMIN_USER_ID", "").strip(),
            supabase_secret_key=getenv("SUPABASE_SECRET_KEY", "").strip(),
            supabase_publishable_key=getenv("SUPABASE_PUBLISHABLE_KEY", "").strip(),
            self_registration=flag("AUTH_SELF_REGISTRATION", "true"),
            member_capacity=int(getenv("AUTH_MEMBER_CAPACITY", "50")),
            default_monthly_quota=int(getenv("AUTH_DEFAULT_MONTHLY_QUOTA", "1000")),
            retention_days=int(getenv("TRANSLATION_RETENTION_DAYS", "30")),
        )


SETTINGS = Settings.from_environment()
BACKEND_PORT = SETTINGS.backend_port
