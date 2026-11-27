"""
Cross-platform persistent Monday.com Chrome session manager and board locker.
Runs on CDP port 9240 with profile profiles/monday_session/.
Works identically across macOS and Windows.
Zero osascript / Zero CoreGraphics dependencies.
"""

import os
import re
import sys
import time
import json
import socket
import logging
import platform
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional, Tuple

from playwright.sync_api import sync_playwright, Page, BrowserContext, Browser

from src.utils.paths import (
    APP_ROOT,
    CONFIG_FILE,
    MONDAY_SESSION_DIR,
    get_chrome_executable,
    get_machine_id
)

logger = logging.getLogger("MondaySession")

MONDAY_CDP_PORT = 9240
BOARD_URL_PATTERN = re.compile(r"monday\.com/boards/(\d+)")


def is_port_in_use(port: int) -> bool:
    """Check if TCP port is already open and accepting connections."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def load_app_config() -> Dict[str, Any]:
    """Load or initialize ./config/app_config.json."""
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Could not parse {CONFIG_FILE}: {e}")
            
    default_cfg = {
        "machine_id": get_machine_id(),
        "locked_board_id": None,
        "locked_board_url": None,
        "locked_board_title": None,
        "column_mapping": {
            "student_name": None,
            "email": None,
            "password": None,
            "status": None,
            "owner": None
        },
        "operating_window": {
            "start_time": "06:01",
            "end_time": "22:00",
            "timezone": "Asia/Kolkata"
        },
        "pacing": {
            "min_cycle_sec": 360,
            "max_cycle_sec": 600,
            "micro_break_min_frequency": 3,
            "micro_break_max_frequency": 5,
            "micro_break_min_duration_sec": 240,
            "micro_break_max_duration_sec": 540,
            "meal_break_1_window_start": "12:30",
            "meal_break_1_window_end": "14:30",
            "meal_break_1_min_duration_sec": 1500,
            "meal_break_1_max_duration_sec": 2700,
            "meal_break_2_window_start": "18:30",
            "meal_break_2_window_end": "20:30",
            "meal_break_2_min_duration_sec": 1200,
            "meal_break_2_max_duration_sec": 2100
        },
        "cdp_ports": {
            "monday_session": MONDAY_CDP_PORT,
            "worker_1": 9241,
            "worker_2": 9242
        }
    }
    save_app_config(default_cfg)
    return default_cfg


def save_app_config(cfg: Dict[str, Any]) -> None:
    """Save configuration dictionary to ./config/app_config.json."""
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def launch_monday_chrome(target_url: Optional[str] = None) -> subprocess.Popen:
    """
    Launch dedicated persistent Chrome session for Monday.com on port 9240.
    Cross-platform support: macOS, Windows, Linux.
    """
    if is_port_in_use(MONDAY_CDP_PORT):
        logger.info(f"Monday Chrome session already running on port {MONDAY_CDP_PORT}.")
        return None

    chrome_bin = get_chrome_executable()
    logger.info(f"Launching persistent Monday Chrome session using: {chrome_bin}")

    initial_url = target_url or "https://auth.monday.com/auth/login_monday/"
    cmd = [
        chrome_bin,
        f"--remote-debugging-port={MONDAY_CDP_PORT}",
        f"--user-data-dir={str(MONDAY_SESSION_DIR.resolve())}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
        "--window-size=1600,1000",
        initial_url
    ]

    # Windows creation flag to prevent console window popup
    creationflags = 0
    start_new_session = False
    if platform.system().lower() == "windows":
        creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    else:
        start_new_session = True

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        start_new_session=start_new_session
    )

    # Wait for CDP port to open
    t0 = time.time()
    while time.time() - t0 < 15.0:
        if is_port_in_use(MONDAY_CDP_PORT):
            logger.info(f"Monday Chrome successfully listening on port {MONDAY_CDP_PORT}.")
            break
        time.sleep(0.4)

    if not is_port_in_use(MONDAY_CDP_PORT):
        raise RuntimeError(f"Failed to start Monday Chrome session on port {MONDAY_CDP_PORT}")

    return proc


def detect_board_columns(page: Page) -> Dict[str, Any]:
    """
    Dynamically inspect [role='columnheader'] and table header elements to detect:
    - student_name
    - email
    - password
    - status
    - owner
    Returns dictionary with column indices, titles, and identifier classes.
    """
    logger.info("Dynamically detecting board column headers from DOM...")
    js_detect = """() => {
        const headers = Array.from(document.querySelectorAll('[role="columnheader"], .column-header, .header-cell, [data-testid*="header"]'));
        const cols = [];
        
        headers.forEach((h, idx) => {
            const text = (h.innerText || h.textContent || '').trim().replace(/\\s+/g, ' ');
            const aria = (h.getAttribute('aria-label') || '').trim();
            const colId = (h.getAttribute('data-column-id') || h.getAttribute('id') || '');
            const classNames = (h.className || '');
            
            // Extract col-identifier class if present
            const classMatch = classNames.match(/col-identifier-[a-zA-Z0-9_]+/);
            const identifier = classMatch ? classMatch[0] : '';
            
            if (text || aria || colId) {
                cols.push({
                    index: idx,
                    title: text || aria,
                    aria: aria,
                    col_id: colId,
                    identifier: identifier,
                    raw_classes: classNames
                });
            }
        });
        
        // Match semantic roles
        let student_name = null;
        let email = null;
        let password = null;
        let status = null;
        let owner = null;
        
        cols.forEach(c => {
            const norm = (c.title + ' ' + c.aria + ' ' + c.col_id + ' ' + c.identifier).toLowerCase();
            
            // Status column
            if (!status && (norm.includes('status') || norm.includes('url_status') || norm.includes('state'))) {
                status = c;
            }
            // Password column
            else if (!password && (norm.includes('password') || norm.includes('pass') || norm.includes('pwd'))) {
                password = c;
            }
            // Email column
            else if (!email && (norm.includes('email') || norm.includes('mail') || norm.includes('id') || norm.includes('username') || norm.includes('user'))) {
                email = c;
            }
            // Owner / Person column
            else if (!owner && (norm.includes('owner') || norm.includes('person') || norm.includes('assign') || norm.includes('people'))) {
                owner = c;
            }
            // Student / Item name column
            else if (!student_name && (norm.includes('name') || norm.includes('student') || norm.includes('item') || norm.includes('title'))) {
                student_name = c;
            }
        });
        
        // If student_name was not matched, default to the first column (typically the item name in Monday)
        if (!student_name && cols.length > 0) {
            student_name = cols[0];
        }
        
        return {
            all_columns: cols,
            mapping: {
                student_name: student_name,
                email: email,
                password: password,
                status: status,
                owner: owner
            }
        };
    }"""
    
    try:
        res = page.evaluate(js_detect)
        logger.info(f"Detected column mapping: {res.get('mapping')}")
        return res
    except Exception as e:
        logger.warning(f"Error inspecting board headers: {e}")
        return {"all_columns": [], "mapping": {}}


class MondaySessionManager:
    """
    Manages operator login, click-to-lock board detection, and board switching.
    """

    def __init__(self):
        self.config = load_app_config()

    def get_locked_board(self) -> Optional[Dict[str, Any]]:
        """Return currently saved locked board if available."""
        self.config = load_app_config()
        if self.config.get("locked_board_url"):
            return {
                "board_id": self.config.get("locked_board_id"),
                "board_url": self.config.get("locked_board_url"),
                "board_title": self.config.get("locked_board_title"),
                "column_mapping": self.config.get("column_mapping", {})
            }
        return None

    def switch_board(self) -> None:
        """Clear locked board from config so operator can select a new board."""
        self.config = load_app_config()
        self.config["locked_board_id"] = None
        self.config["locked_board_url"] = None
        self.config["locked_board_title"] = None
        self.config["column_mapping"] = {}
        save_app_config(self.config)
        logger.info("[SWITCH_BOARD] Cleared locked board configuration. Operator can now select a new board.")

    def open_and_lock_board(self, switch_board: bool = False, timeout_sec: int = 300) -> Dict[str, Any]:
        """
        Interactive Onboarding / Board Locking:
        1. If already locked and not switch_board, verifies session and returns board info.
        2. If not locked (or switch_board), opens Chrome and monitors for user to click board.
        3. Locks onto the clicked board, extracts columns, saves to config, and returns info.
        """
        if switch_board:
            self.switch_board()

        current = self.get_locked_board()
        target_url = current["board_url"] if current else "https://auth.monday.com/auth/login_monday/"

        # Ensure Chrome is running
        launch_monday_chrome(target_url=target_url)

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{MONDAY_CDP_PORT}")
            context = browser.contexts[0]
            
            # Find active Monday tab or open new
            page = None
            for pg in context.pages:
                if "monday.com" in pg.url:
                    page = pg
                    break
            if not page:
                page = context.pages[0] if context.pages else context.new_page()

            # If already locked and valid, just ensure loaded
            if current and not switch_board:
                logger.info(f"[ONBOARDING] Using existing locked board: {current['board_title']} ({current['board_url']})")
                if current["board_url"] not in page.url:
                    page.goto(current["board_url"], wait_until="domcontentloaded", timeout=45000)
                # Refresh column mapping
                time.sleep(2.0)
                col_info = detect_board_columns(page)
                if col_info.get("mapping"):
                    self.config["column_mapping"] = col_info["mapping"]
                    save_app_config(self.config)
                return current

            # Interactive Waiting: Operator logs into Gmail and navigates to assigned board
            print("\n" + "=" * 76)
            print("   MONDAY.COM DESKTOP BOARD ONBOARDING SETUP   ")
            print("=" * 76)
            print("1. In the opened Chrome window, log in with your Gmail / Google account.")
            print("2. Once logged in, click your assigned Monday.com board.")
            print("-> The system is monitoring the browser and will automatically lock onto it!")
            print("=" * 76 + "\n")

            logger.info("Waiting for operator to log into Gmail and navigate to any board matching '/boards/<id>'...")

            t0 = time.time()
            detected_board_id = None
            detected_board_url = None
            active_board_page = None

            while time.time() - t0 < timeout_sec:
                for pg in context.pages:
                    url = pg.url
                    match = BOARD_URL_PATTERN.search(url)
                    if match:
                        detected_board_id = match.group(1)
                        # Normalize base board URL
                        base_match = re.match(r"(https://[^/]+/boards/\d+)", url)
                        detected_board_url = base_match.group(1) if base_match else url
                        active_board_page = pg
                        break

                if detected_board_id and active_board_page:
                    logger.info(f"Detected board URL: {detected_board_url} (Board ID: {detected_board_id})")
                    break

                time.sleep(1.0)

            if not detected_board_id or not active_board_page:
                raise TimeoutError(f"Operator did not navigate to a Monday.com board within {timeout_sec}s.")

            # Wait for board table to render
            logger.info("Waiting for board data to render in DOM...")
            time.sleep(3.0)

            # Extract board title
            board_title = active_board_page.evaluate("""() => {
                const titleEl = document.querySelector('[data-testid="board-header-title"], h1, .board-name, [data-testid="board-name"]');
                if (titleEl && titleEl.innerText) return titleEl.innerText.trim();
                const docTitle = document.title || '';
                return docTitle.split('|')[0].trim() || 'Monday Board ' + window.location.pathname;
            }""")
            if not board_title:
                board_title = f"Monday Board {detected_board_id}"

            # Detect columns
            col_info = detect_board_columns(active_board_page)

            # Save to app_config.json
            self.config["locked_board_id"] = detected_board_id
            self.config["locked_board_url"] = detected_board_url
            self.config["locked_board_title"] = board_title
            self.config["column_mapping"] = col_info.get("mapping", {})
            save_app_config(self.config)

            logger.info("=" * 76)
            logger.info(f"[ONBOARDING] Successfully Locked onto Board: '{board_title}' (ID: {detected_board_id})")
            logger.info(f"[ONBOARDING] URL: {detected_board_url}")
            logger.info(f"[ONBOARDING] Mapped Columns: {list(self.config['column_mapping'].keys())}")
            logger.info("=" * 76)

            return {
                "board_id": detected_board_id,
                "board_url": detected_board_url,
                "board_title": board_title,
                "column_mapping": self.config["column_mapping"]
            }

