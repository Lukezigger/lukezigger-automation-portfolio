"""Browser session manager managing persistent normal context and isolated ephemeral Adobe contexts."""

import os
import gc
import json
import logging
from pathlib import Path
from typing import Optional, Tuple
from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page, Playwright

logger = logging.getLogger(__name__)


class BrowserSessionManager:
    """
    Manages Playwright browser lifecycles:
    - Persistent normal context for employee's monday.com and Google Form tabs.
    - Strictly isolated, single-use private contexts for each Adobe Express account.
    - Guarantees complete disposal of Adobe cookies/storage after every task.
    - Enforces single Adobe account execution at a time.
    """

    def __init__(
        self,
        chrome_path: Optional[str] = None,
        user_data_dir: str = "./browser_profile",
        headless: bool = False,
        action_timeout_ms: int = 60000
    ):
        from src.platform import get_platform_adapter
        self.platform_adapter = get_platform_adapter()
        self.chrome_path = chrome_path or self.platform_adapter.discover_chrome() or "chrome"
        self.user_data_dir = Path(user_data_dir)
        self.user_data_dir.mkdir(parents=True, exist_ok=True)
        self.storage_state_file = self.user_data_dir / "monday_auth_state.json"
        self.headless = headless
        self.action_timeout_ms = action_timeout_ms

        self.playwright: Optional[Playwright] = None
        self.browser: Optional[Browser] = None
        self.normal_context: Optional[BrowserContext] = None
        self.monday_page: Optional[Page] = None
        self.form_page: Optional[Page] = None

        self._active_adobe_context: Optional[BrowserContext] = None
        self._active_adobe_page: Optional[Page] = None
        self._current_adobe_task_id: Optional[str] = None

    def start(self) -> None:
        """Launch Chrome and initialize normal context."""
        if self.playwright is not None:
            return

        logger.info("Starting Playwright and launching Chrome...")
        # Ensure thread is attached to interactive desktop if running on Windows WinSta0
        self.platform_adapter.attach_interactive_desktop()

        self.playwright = sync_playwright().start()

        # Launch arguments optimized for low RAM (4 GB) and visible desktop rendering
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-default-browser-check",
            "--no-first-run",
            "--disable-default-apps",
            "--disable-extensions",
            "--disable-sync",
            "--disable-translate",
            "--metrics-recording-only",
            "--mute-audio",
            # Suppress unnecessary Local Network Access (LNA) prompts for loopback/companion probes
            "--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessPrompt,BlockInsecurePrivateNetworkRequests"
        ]
        if not self.headless:
            if self.platform_adapter.name == "windows":
                launch_args.extend([
                    "--start-maximized",
                    "--window-position=0,0"
                ])
            else:
                launch_args.extend([
                    "--window-size=1920,1080",
                    "--window-position=0,0"
                ])

        from src.utils.paths import is_8gb_safe_mode, LOW_RAM_CHROMIUM_FLAGS
        if is_8gb_safe_mode():
            logger.info("8 GB RAM Safe Mode detected: applying low-memory Chromium launch flags.")
            launch_args.extend(LOW_RAM_CHROMIUM_FLAGS)

        self.browser = None
        # 1. Try executable_path if exists
        if self.chrome_path and Path(self.chrome_path).exists():
            try:
                self.browser = self.playwright.chromium.launch(
                    executable_path=self.chrome_path,
                    headless=self.headless,
                    args=launch_args
                )
            except Exception as e:
                logger.warning(f"Could not launch Chrome via executable_path {self.chrome_path}: {e}. Trying channel='chrome'.")

        # 2. Fallback to channel="chrome" (system-installed Google Chrome)
        if not self.browser:
            try:
                self.browser = self.playwright.chromium.launch(
                    channel="chrome",
                    headless=self.headless,
                    args=launch_args
                )
            except Exception as e:
                logger.warning(f"Could not launch via channel='chrome': {e}. Trying default bundled Chromium.")

        # 3. Fallback to default Playwright Chromium
        if not self.browser:
            try:
                self.browser = self.playwright.chromium.launch(
                    headless=self.headless,
                    args=launch_args
                )
            except Exception as e:
                raise RuntimeError(f"All Playwright Chromium / Chrome launch attempts failed: {e}")

        # Initialize normal context for monday.com & Google Forms
        storage_path = str(self.storage_state_file) if self.storage_state_file.exists() else None
        context_kwargs = {
            "storage_state": storage_path,
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        }
        if self.headless:
            context_kwargs["viewport"] = {"width": 1280, "height": 800}
        else:
            context_kwargs["no_viewport"] = True

        self.normal_context = self.browser.new_context(**context_kwargs)
        self.normal_context.set_default_timeout(self.action_timeout_ms)

        # Create base pages
        self.monday_page = self.normal_context.new_page()
        logger.info("Browser initialized with persistent normal context.")

    def save_normal_storage_state(self) -> None:
        """Save employee's session state (monday.com cookies/storage) to disk."""
        if self.normal_context and self.storage_state_file:
            try:
                self.normal_context.storage_state(path=str(self.storage_state_file))
                logger.info("Saved employee session storage state.")
            except Exception as err:
                logger.warning(f"Could not save storage state: {err}")

    # --- Adobe Isolated Context Lifecycle ---

    def create_isolated_adobe_context(self, task_id: str) -> Tuple[BrowserContext, Page]:
        """
        Create a completely fresh, isolated private browser context for an Adobe task.
        Enforces one Adobe account at a time.
        Verifies genuine isolation (empty initial storage & cookies).
        """
        if self._active_adobe_context is not None:
            logger.warning(
                f"Lingering Adobe context detected for task '{self._current_adobe_task_id}'. Disposing before opening fresh context."
            )
            self.close_isolated_adobe_context()

        if not self.browser:
            raise RuntimeError("Browser is not running. Call start() first.")

        logger.info(f"Creating fresh isolated private context for task: {task_id}")
        
        # Fresh context without any storage state or cookies
        context_kwargs = {
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        }
        if self.headless:
            context_kwargs["viewport"] = {"width": 1366, "height": 768}
        else:
            context_kwargs["no_viewport"] = True

        adobe_context = self.browser.new_context(**context_kwargs)
        adobe_context.set_default_timeout(self.action_timeout_ms)

        # Verify genuine isolation
        cookies = adobe_context.cookies()
        if len(cookies) > 0:
            adobe_context.close()
            raise RuntimeError(f"Isolation verification failed: new context contained {len(cookies)} cookies.")

        page = adobe_context.new_page()

        # Safely abort unnecessary local loopback requests from express.adobe.com to localhost/127.0.0.1
        # This prevents Chrome from showing "express.adobe.com wants to access other apps and services on this device"
        # without granting device permissions or using UI locators against browser chrome.
        import re
        loopback_pattern = re.compile(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(:\d+)?/.*", re.I)
        try:
            page.route(loopback_pattern, lambda route: route.abort("blockedbyclient"))
        except Exception as e:
            logger.debug(f"Loopback route setup note: {e}")

        if not self.headless:
            try:
                page.bring_to_front()
                self.bring_window_to_front()
            except Exception:
                pass

        self._active_adobe_context = adobe_context
        self._active_adobe_page = page
        self._current_adobe_task_id = task_id

        try:
            adobe_context.on("close", lambda *_args: self._clear_adobe_context_refs(adobe_context))
        except Exception:
            pass

        return adobe_context, page

    def bring_window_to_front(self) -> None:
        """Ensure Chrome window is unminimized, restored, and brought to foreground on Windows."""
        try:
            import ctypes
            import ctypes.wintypes

            user32 = ctypes.windll.user32

            def enum_windows_proc(hwnd, lParam):
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buff = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buff, length + 1)
                        title = buff.value.lower()
                        if "chrome" in title or "adobe" in title or "monday" in title:
                            user32.ShowWindow(hwnd, 3)  # 3 = SW_MAXIMIZE
                            user32.BringWindowToTop(hwnd)
                            user32.SetForegroundWindow(hwnd)
                return True

            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
            user32.EnumWindows(WNDENUMPROC(enum_windows_proc), 0)
        except Exception as err:
            logger.debug(f"Could not bring window to front via Win32: {err}")

    def _clear_adobe_context_refs(self, ctx=None) -> None:
        """Reset tracked isolated Adobe context references when that context closes."""
        if ctx is None or ctx is self._active_adobe_context:
            self._active_adobe_context = None
            self._active_adobe_page = None
            self._current_adobe_task_id = None

    def close_isolated_adobe_context(self) -> None:
        """
        Close the active Adobe private context, destroying all pages, cookies,
        and session storage. Never affects normal employee context.
        """
        if self._active_adobe_context is not None:
            task_id = self._current_adobe_task_id
            logger.info(f"Disposing isolated Adobe context for task: {task_id}")
            try:
                if self._active_adobe_page and not self._active_adobe_page.is_closed():
                    self._active_adobe_page.close()
            except Exception as err:
                logger.debug(f"Error closing Adobe page: {err}")

            try:
                self._active_adobe_context.close()
            except Exception as err:
                logger.warning(f"Error closing Adobe context: {err}")

            self._clear_adobe_context_refs()
            
            # Force memory reclaim on 4 GB machine
            gc.collect()
            logger.info(f"Disposed Adobe context and reclaimed memory for task: {task_id}")

    def get_or_create_form_page(self) -> Page:
        """Get or create normal browser tab for Google Form."""
        if not self.normal_context:
            raise RuntimeError("Normal context is not initialized.")
        if self.form_page is None or self.form_page.is_closed():
            self.form_page = self.normal_context.new_page()
        return self.form_page

    def stop(self) -> None:
        """Gracefully stop browser and save normal session."""
        logger.info("Stopping browser session manager...")
        self.close_isolated_adobe_context()
        self.save_normal_storage_state()

        if self.normal_context:
            try:
                self.normal_context.close()
            except Exception:
                pass
            self.normal_context = None

        if self.browser:
            try:
                self.browser.close()
            except Exception:
                pass
            self.browser = None

        if self.playwright:
            try:
                self.playwright.stop()
            except Exception:
                pass
            self.playwright = None

        gc.collect()
        logger.info("Browser session stopped.")

