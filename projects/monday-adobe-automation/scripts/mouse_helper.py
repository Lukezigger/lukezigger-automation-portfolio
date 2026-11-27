"""
Cross-platform mouse, JavaScript execution, and screenshot helper.
Communicates via Playwright CDP over the persistent Monday.com session (CDP port 9240).
Eliminates all macOS-only `osascript` and `CoreGraphics` ctypes dependencies.
Runs identically on macOS and Windows.
"""

import sys
import time
from pathlib import Path
from typing import Tuple
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent / "LukeZigger-Adobe-Agent-2-IsolatedDev"
sys.path.insert(0, str(REPO_ROOT))

from src.utils.paths import ARTIFACT_DIR, EVIDENCE_DIR

MONDAY_CDP_PORT = 9240


def _get_active_monday_page(port: int = MONDAY_CDP_PORT):
    """Helper to acquire active Monday page from CDP session."""
    p = sync_playwright().start()
    browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    ctx = browser.contexts[0]
    page = None
    for pg in ctx.pages:
        if "monday.com" in pg.url:
            page = pg
            break
    if not page:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
    return p, browser, page


def run_chrome_js(js_code: str, port: int = MONDAY_CDP_PORT) -> Tuple[str, str]:
    """
    Execute JavaScript inside the active Monday Chrome session via Playwright CDP.
    Returns (stdout_str, stderr_str).
    """
    p = None
    browser = None
    try:
        p, browser, page = _get_active_monday_page(port)
        result = page.evaluate(js_code)
        out_str = str(result) if result is not None else ""
        return out_str, ""
    except Exception as e:
        return "", str(e)
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if p:
            try:
                p.stop()
            except Exception:
                pass


def mouse_click(x: int, y: int, port: int = MONDAY_CDP_PORT) -> None:
    """Dispatches a mouse click inside the active Monday Chrome tab."""
    p = None
    browser = None
    try:
        p, browser, page = _get_active_monday_page(port)
        page.mouse.click(x, y)
        time.sleep(0.1)
    except Exception as e:
        print(f"[mouse_helper] Click failed: {e}")
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if p:
            try:
                p.stop()
            except Exception:
                pass


def capture_screen(name: str, port: int = MONDAY_CDP_PORT) -> None:
    """Takes a screenshot of the active Monday Chrome tab and saves it locally."""
    p = None
    browser = None
    try:
        p, browser, page = _get_active_monday_page(port)
        save_path = ARTIFACT_DIR / name
        page.screenshot(path=str(save_path))
        print(f"Captured screen -> {save_path}")
    except Exception as e:
        print(f"[mouse_helper] Screenshot capture failed: {e}")
    finally:
        if browser:
            try:
                browser.close()
            except Exception:
                pass
        if p:
            try:
                p.stop()
            except Exception:
                pass


if __name__ == "__main__":
    out, err = run_chrome_js("(() => JSON.stringify({ url: window.location.href, title: document.title }))()")
    print("Output:", out)
    if err:
        print("Error:", err)
