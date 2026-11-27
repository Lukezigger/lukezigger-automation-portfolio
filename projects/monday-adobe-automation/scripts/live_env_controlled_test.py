"""
LUKEZIGGER AI — AGENT 2 CONTROLLED LIVE-ENVIRONMENT TEST
Tests Step 1 (Browser Launch) and Step 2 (Template Navigation) against live Adobe Express on isolated port 9251.
Halts at authentication boundary if no dedicated test credentials are provided.
"""

import os
import sys
import time
import subprocess
import urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

ISOLATED_ROOT = Path("/Users/operator/Downloads/LukeZigger-Handover-Verification/LukeZigger-Adobe-Agent-2-IsolatedDev")
PROFILE_DIR = ISOLATED_ROOT / "profiles" / "worker_2" / "adobe"
EVIDENCE_DIR = ISOLATED_ROOT / "pilot_evidence" / "live_test"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

CHROME_PATH = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PORT = 9251

TEMPLATE_URL = (
    "https://express.adobe.com/design/template/"
    "urn:aaid:sc:VA6C2:<TEMPLATE_ID>"
    "?width=1080&height=1350&unit=px&format=jpg&category=design"
)

def is_cdp_ready(port):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.0)
        return True
    except Exception:
        return False

def run_test():
    proc = None
    if not is_cdp_ready(PORT):
        print(f"[AGENT_2] Launching isolated Chrome on port {PORT}...")
        cmd = [
            CHROME_PATH,
            f"--remote-debugging-port={PORT}",
            f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-blink-features=AutomationControlled",
            "--disable-default-apps",
            "--disable-extensions",
            "--disable-sync",
            "--metrics-recording-only",
            "--mute-audio",
            "--headless=new",
            "--window-size=1920,1080",
            "about:blank"
        ]
        proc = subprocess.Popen(cmd)
        for _ in range(20):
            time.sleep(0.5)
            if is_cdp_ready(PORT):
                break
    
    assert is_cdp_ready(PORT), f"Failed to connect to CDP on port {PORT}"
    print(f"[AGENT_2] Connected to isolated Chrome on port {PORT} successfully!")

    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
        ctx = b.contexts[0]
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        print(f"[AGENT_2] Navigating to Adobe Express template: {TEMPLATE_URL[:70]}...")
        page.goto(TEMPLATE_URL, wait_until="domcontentloaded", timeout=45000)
        time.sleep(5.0)

        current_url = page.url
        print(f"[AGENT_2] Page reached URL: {current_url}")

        screenshot_path = EVIDENCE_DIR / "agent2_template_navigation_live.png"
        page.screenshot(path=str(screenshot_path))
        print(f"[AGENT_2] Screenshot captured: {screenshot_path}")

        # Check for authentication indicators
        has_login_button = page.locator("button:has-text('Sign in'), a:has-text('Sign in'), [aria-label*='Sign in']").count() > 0
        has_auth_url = "auth" in current_url.lower() or "identity.adobe.com" in current_url.lower()
        print(f"[AGENT_2] Auth Indicators: has_login_button={has_login_button}, has_auth_url={has_auth_url}")

        b.close()

    if proc:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()

    return {
        "port": PORT,
        "current_url": current_url,
        "screenshot": str(screenshot_path),
        "auth_required": has_login_button or has_auth_url or "express.adobe.com" in current_url
    }

if __name__ == "__main__":
    res = run_test()
    print("TEST_RESULT:", res)

