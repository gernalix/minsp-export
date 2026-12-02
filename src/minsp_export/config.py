from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PORTAL_HOME = "https://minsundhedsplatform.dk/MyChartPPR1/app/home"
PORTAL_HOST = "minsundhedsplatform.dk"
PORTAL_PATH_PREFIX = "/mychartppr1/"


def is_portal_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (
            parts.scheme == "https"
            and parts.hostname == PORTAL_HOST
            and parts.port in (None, 443)
            and parts.username is None
            and parts.password is None
            and parts.path.lower().startswith(PORTAL_PATH_PREFIX)
        )
    except ValueError:
        return False

DEFAULT_PROFILE_DIR = Path.home() / ".local" / "share" / "minsp-export" / "chrome-profile"
DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "MinSP" / "export"

BLOCKED_URL_TOKENS = (
    "logout",
    "logoff",
    "signout",
    "delete",
    "removeaccount",
    "cancelappointment",
    "cancelvisit",
    "makepayment",
    "payment/submit",
    "composemessage",
    "sendmessage",
    "scheduleappointment",
    "schedulevisit",
    "refillrequest",
    "proxyaccess/request",
    "home/error",
)

SAFE_REVEAL_LABELS = (
    "vis mere",
    "se mere",
    "show more",
    "load more",
)


@dataclass(slots=True)
class Settings:
    output_dir: Path = DEFAULT_OUTPUT_DIR
    profile_dir: Path = DEFAULT_PROFILE_DIR
    browser_channel: str = "chrome"
    targeted_reads: bool = True
    adopt_legacy_archive: bool = False
    max_pages: int = 10_000
    max_depth: int = 24
    max_retries: int = 3
    navigation_timeout_ms: int = 45_000
    settle_ms: int = 900
