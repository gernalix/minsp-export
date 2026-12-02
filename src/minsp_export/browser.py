from __future__ import annotations

from pathlib import Path
from .config import PORTAL_HOME, Settings, is_portal_url
from .storage import secure_dir


class AuthRequired(RuntimeError):
    pass


class BrowserSession:
    def __init__(self, settings: Settings, *, headless: bool = False):
        self.settings = settings
        self.headless = headless
        self._playwright = None
        self.context = None
        self.page = None

    def __enter__(self) -> "BrowserSession":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "playwright is required. Install it using the Fedora system/user Python policy."
            ) from exc

        secure_dir(Path(self.settings.profile_dir))
        self._playwright = sync_playwright().start()
        self.context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(self.settings.profile_dir),
            channel=self.settings.browser_channel,
            headless=self.headless,
            accept_downloads=True,
            service_workers="block",
            viewport={"width": 1440, "height": 1000},
        )
        self.context.set_default_navigation_timeout(self.settings.navigation_timeout_ms)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.context is not None:
            self.context.close()
        if self._playwright is not None:
            self._playwright.stop()

    @staticmethod
    def looks_logged_out(url: str) -> bool:
        u = url.lower()
        return "authentication/login" in u or ("/login" in u and "mychartppr1" in u)

    @staticmethod
    def is_authenticated_portal_url(url: str) -> bool:
        return is_portal_url(url) and not BrowserSession.looks_logged_out(url)

    def ensure_authenticated(self) -> str:
        assert self.page is not None
        # Probe a normal portal page, never drive the identity-provider flow.
        if not self.is_authenticated_portal_url(self.page.url):
            self.page.goto(PORTAL_HOME, wait_until="domcontentloaded")
        if not self.is_authenticated_portal_url(self.page.url):
            raise AuthRequired("AUTH_REQUIRED: no active Min Sundhedsplatform session")
        return self.page.url
