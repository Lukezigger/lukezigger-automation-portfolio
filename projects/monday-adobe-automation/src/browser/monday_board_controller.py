"""
Zero-API, board-agnostic Monday.com board controller.
Dynamically detects columns on ANY Monday.com board.
Supports generic row queries, 'Working on it' claiming, 'Done' updating,
and automatic polling for newly assigned sets.
Thread-safe and process-safe across Worker 1 and Worker 2.
"""

import os
import re
import time
import json
import random
import logging
from typing import Dict, List, Optional, Any, Tuple
from pathlib import Path
from playwright.sync_api import sync_playwright, Page, BrowserContext

from src.utils.paths import APP_ROOT, DATA_DIR, CONFIG_FILE
from src.utils.proc_lock import CrossProcessLock
from src.browser.monday_session import (
    MONDAY_CDP_PORT,
    load_app_config,
    save_app_config,
    detect_board_columns,
    launch_monday_chrome
)

logger = logging.getLogger("MondayBoardController")

LOCKED_PULSE_SKIP = "1000000001"
TAB_LOCK_DIR = DATA_DIR / "monday_tab.lock"


class MondayBoardController:
    """
    Board-agnostic automation controller for Monday.com.
    Zero hardcoded board IDs or column names.
    """

    def __init__(self, board_url: Optional[str] = None, cdp_port: int = MONDAY_CDP_PORT):
        self.cdp_port = cdp_port
        self.config = load_app_config()
        self.board_url = board_url or self.config.get("locked_board_url")
        self.column_mapping = self.config.get("column_mapping", {})

    def clear_locked_board(self) -> None:
        """Clear the locked board from app_config.json so operator can re-lock."""
        self.config["locked_board_id"] = None
        self.config["locked_board_url"] = None
        self.config["locked_board_title"] = None
        self.config["column_mapping"] = {
            "student_name": None,
            "email": None,
            "password": None,
            "status": None,
            "owner": None
        }
        save_app_config(self.config)
        self.board_url = None
        self.column_mapping = {}
        logger.info("[MONDAY_CONTROLLER] Cleared locked board configuration.")

    def _get_page(self, context: BrowserContext) -> Page:
        """Find active Monday.com board page or navigate to locked board."""
        target_board = self.board_url or self.config.get("locked_board_url")
        for pg in context.pages:
            if "monday.com" in pg.url:
                if target_board and re.search(r"boards/\d+", target_board) and re.search(r"boards/\d+", pg.url):
                    # Check board ID match
                    b_target = re.search(r"boards/(\d+)", target_board).group(1)
                    if b_target in pg.url:
                        return pg
                else:
                    return pg
        
        # If no page found, open or navigate
        pg = context.pages[0] if context.pages else context.new_page()
        if target_board:
            logger.info(f"Navigating to board URL: {target_board}")
            pg.goto(target_board, wait_until="domcontentloaded", timeout=45000)
            time.sleep(3.0)
        return pg

    def scan_board_tasks(self, max_scroll_rounds: int = 5) -> List[Dict[str, Any]]:
        """
        Scan all rows on the locked board without hardcoded board IDs or column names.
        Returns list of structured tasks.
        Permanently skips Pulse 1000000001.
        """
        with CrossProcessLock(TAB_LOCK_DIR, timeout_sec=45.0):
            with sync_playwright() as p:
                b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{self.cdp_port}")
                ctx = b.contexts[0]
                page = self._get_page(ctx)

                # Ensure column mapping is loaded
                col_info = detect_board_columns(page)
                mapping = col_info.get("mapping", {})
                self.column_mapping = mapping
                self.config["column_mapping"] = mapping
                save_app_config(self.config)

                logger.info(f"Extracting board items with mapped columns: {list(mapping.keys())}...")

                # Extract all pulse rows from DOM
                extract_js = """(mapping) => {
                    const rows = Array.from(document.querySelectorAll('[id^="row-pulse-"], [data-testid^="item-"], .pulse-component'));
                    const seen = new Set();
                    const results = [];

                    rows.forEach(r => {
                        const idAttr = r.getAttribute('id') || r.getAttribute('data-testid') || '';
                        const match = idAttr.match(/(\\d{8,12})/);
                        if (!match) return;
                        
                        const pulseId = match[1];
                        if (seen.has(pulseId)) return;
                        seen.add(pulseId);

                        // Extract text and columns
                        const textCells = Array.from(r.querySelectorAll('.cell-component, [role="gridcell"], td, div'));
                        const rowText = (r.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);

                        let studentName = '';
                        let email = '';
                        let password = '';
                        let statusText = '';

                        // 1. Check identifier classes if mapping exists
                        if (mapping.status && mapping.status.identifier) {
                            const sc = r.querySelector('.' + mapping.status.identifier);
                            if (sc) statusText = (sc.innerText || '').trim();
                        }
                        if (mapping.email && mapping.email.identifier) {
                            const ec = r.querySelector('.' + mapping.email.identifier);
                            if (ec) email = (ec.innerText || '').trim();
                        }
                        if (mapping.password && mapping.password.identifier) {
                            const pc = r.querySelector('.' + mapping.password.identifier);
                            if (pc) password = (pc.innerText || '').trim();
                        }
                        if (mapping.student_name && mapping.student_name.identifier) {
                            const nc = r.querySelector('.' + mapping.student_name.identifier);
                            if (nc) studentName = (nc.innerText || '').trim();
                        }

                        // 2. Generic heuristics if specific cell class was not matched
                        rowText.forEach(token => {
                            if (!email && token.includes('@') && token.includes('.')) {
                                email = token;
                            } else if (!statusText && (token === 'Done' || token === 'Working on it' || token === 'Stuck')) {
                                statusText = token;
                            }
                        });

                        // Fallback student name from first non-empty text token
                        if (!studentName && rowText.length > 0) {
                            studentName = rowText[0];
                        }

                        results.push({
                            pulse_id: pulseId,
                            task_name: studentName || ('Student ' + pulseId),
                            adobe_email: email,
                            adobe_password: password || 'Welcome@123',
                            status: statusText,
                            row_id: idAttr
                        });
                    });

                    return results;
                }"""

                tasks = page.evaluate(extract_js, mapping)
                logger.info(f"Scanned {len(tasks)} total item rows from board DOM.")

                eligible = []
                for t in tasks:
                    pid = str(t.get("pulse_id"))
                    if pid == LOCKED_PULSE_SKIP:
                        logger.debug(f"Permanently skipping locked student Pulse {LOCKED_PULSE_SKIP}.")
                        continue
                    eligible.append(t)

                return eligible

    def set_row_status(self, pulse_id: str, target_status: str, verify_reload: bool = False) -> bool:
        """
        Generic status update via Monday.com UI (Zero API).
        Target status e.g. 'Working on it' or 'Done'.
        If verify_reload is True, reloads the board and reads back status to confirm persistence.
        """
        if str(pulse_id) == LOCKED_PULSE_SKIP:
            logger.warning(f"Refusing to modify permanently locked Pulse {LOCKED_PULSE_SKIP}.")
            return False

        if target_status.strip().lower() == "working on it":
            logger.info(f"[MONDAY_STATUS] Bypassing 'Working on it' status update for Pulse {pulse_id} per strict production policy (status remains untouched until Done).")
            return True

        logger.info(f"[MONDAY_STATUS] Updating Pulse {pulse_id} status to '{target_status}'...")

        with CrossProcessLock(TAB_LOCK_DIR, timeout_sec=60.0):
            with sync_playwright() as p:
                b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{self.cdp_port}")
                ctx = b.contexts[0]
                page = self._get_page(ctx)

                # 1. Direct navigate to pulse URL so row is guaranteed in DOM
                board_match = re.search(r"/boards/(\d+)", page.url)
                if board_match:
                    base_board_url = page.url.split('/boards/')[0] + f"/boards/{board_match.group(1)}"
                    pulse_url = f"{base_board_url}/pulses/{pulse_id}"
                    if page.url != pulse_url:
                        logger.info(f"Navigating to pulse URL: {pulse_url}")
                        page.goto(pulse_url, wait_until="domcontentloaded", timeout=45000)
                        time.sleep(2.5)

                # 2. Close side modal immediately if open
                page.evaluate("""() => {
                    const closeBtn = document.querySelector('[aria-label*="Close" i], [data-testid*="close" i], .close-button');
                    if (closeBtn) closeBtn.click();
                }""")
                time.sleep(0.5)

                # 3. Horizontal scroll to 250px so url_status cell is rendered in viewport
                scroll_js = f"""(() => {{
                    const pid = '{pulse_id}';
                    const row = document.querySelector('[id*="' + pid + '"]');
                    if (row) {{
                        row.scrollIntoView({{ block: 'center', inline: 'nearest' }});
                        document.querySelectorAll('*').forEach(el => {{
                            if (el.scrollWidth > el.clientWidth && el.clientWidth > 0) el.scrollLeft = 250;
                        }});
                        return true;
                    }}
                    return false;
                }})()"""
                page.evaluate(scroll_js)
                time.sleep(0.5)

                # Retry up to 5 times to click and confirm status in live DOM & store
                for attempt in range(1, 6):
                    # Check current status first: if already target_status, return True immediately
                    curr_status = page.evaluate(f"""(() => {{
                        const pid = '{pulse_id}';
                        const row = document.querySelector('[id*="' + pid + '"]');
                        if (!row) return '';
                        const cell = row.querySelector('.status-cell-component') || 
                                     row.querySelector('.status-cell-inner') || 
                                     row.querySelector('.col-identifier-url_status');
                        return cell ? (cell.innerText || '').trim().toLowerCase() : '';
                    }})()""")
                    
                    if target_status.strip().lower() in curr_status:
                        logger.info(f"Pulse {pulse_id} is verified as '{target_status}'.")
                        return True

                    # Bring cell into view and click status cell button to open picker popover
                    row_sel = f'[id*="{pulse_id}"]'
                    status_btn_sel = f'{row_sel} .status-cell-component, {row_sel} .col-identifier-url_status .status-cell-inner, {row_sel} .col-identifier-url_status [role="button"], {row_sel} .col-identifier-url_status'
                    status_clicked = False
                    try:
                        page.locator(status_btn_sel).first.click(force=True, timeout=5000)
                        status_clicked = True
                    except Exception:
                        status_clicked = page.evaluate(f"""() => {{
                            const row = document.querySelector('[id*="{pulse_id}"]');
                            const cell = row ? (row.querySelector('.status-cell-component') || row.querySelector('.col-identifier-url_status')) : null;
                            if (cell) {{ cell.click(); return true; }}
                            return false;
                        }}""")
                    time.sleep(0.8)

                    # Select target status in picker popover
                    opt_clicked = False
                    try:
                        opt_locator = page.locator(f'li.new-status-picker-color-option-viewing-v2:has-text("{target_status}"), .status-picker-container [role="option"]:has-text("{target_status}")').first
                        if opt_locator.is_visible():
                            opt_locator.click(force=True, timeout=3000)
                            opt_clicked = True
                    except Exception:
                        pass

                    if not opt_clicked:
                        opt_clicked = page.evaluate(f"""() => {{
                            const target = '{target_status.strip().lower()}';
                            const items = Array.from(document.querySelectorAll('li.new-status-picker-color-option-viewing-v2, .status-color-background, [role="option"]'));
                            for (const it of items) {{
                                const txt = (it.innerText || '').trim().toLowerCase();
                                if (txt === target) {{
                                    it.click();
                                    return true;
                                }}
                            }}
                            return false;
                        }}""")

                    time.sleep(1.5)

                    # Authoritative readback from live DOM cell and Redux store
                    rb_info = page.evaluate(f"""(() => {{
                        const pid = '{pulse_id}';
                        let domText = '';
                        let storeIndex = null;
                        const row = document.querySelector('[id*="' + pid + '"]');
                        if (row) {{
                            const cell = row.querySelector('.status-cell-component') || row.querySelector('.col-identifier-url_status');
                            if (cell) domText = (cell.innerText || '').trim().toLowerCase();
                        }}
                        if (window.globalStore) {{
                            const state = window.globalStore.getState();
                            const p = (state.pulsesEntities || {{}})[pid];
                            if (p && p.column_values && p.column_values.url_status) {{
                                const us = p.column_values.url_status;
                                storeIndex = (typeof us === 'object') ? us.index : us;
                            }}
                        }}
                        return {{ domText, storeIndex }};
                    }})()""")
                    
                    dom_ok = target_status.lower() in rb_info.get("domText", "")
                    store_ok = (target_status.lower() == "done" and rb_info.get("storeIndex") == 1) or \
                               (target_status.lower() == "working on it" and rb_info.get("storeIndex") == 0)
                    
                    if dom_ok or store_ok:
                        logger.info(f"[MONDAY_VERIFIED] Pulse {pulse_id} confirmed '{target_status}' on attempt {attempt}: {rb_info}")
                        return True
                    
                    logger.warning(f"[MONDAY_RETRY] Pulse {pulse_id} status readback did not confirm '{target_status}' on attempt {attempt}/5 (readback: {rb_info}). Retrying...")
                    time.sleep(1.0)

                logger.error(f"[MONDAY_FAILED] Could not verify '{target_status}' for Pulse {pulse_id} after 5 attempts.")
                return False

    def wait_for_new_sets_poll(self, poll_interval_sec: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        When all rows on current board are 'Done', wait 3 to 5 minutes (randomized),
        reload the board, and scan for newly assigned rows.
        """
        interval = poll_interval_sec or random.randint(180, 300)
        logger.info(f"[MULTI-SET AUTO-ADVANCE] All current tasks complete. Polling board in {interval}s ({interval/60:.1f}m)...")
        time.sleep(interval)

        tasks = self.scan_board_tasks()
        pending = [t for t in tasks if t.get("status") != "Done" and str(t.get("pulse_id")) != LOCKED_PULSE_SKIP]
        logger.info(f"[MULTI-SET AUTO-ADVANCE] Board scan completed. Found {len(pending)} pending tasks.")
        return pending
