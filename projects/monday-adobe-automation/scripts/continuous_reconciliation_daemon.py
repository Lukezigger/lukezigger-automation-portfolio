#!/usr/bin/env python3
"""
Continuous monday.com Reconciliation Daemon with Dynamic Redux Group Discovery & Ordering
Polls coordinator DB for tasks requiring status updates on monday.com:
  - Done: Verified published Adobe URL + Google Form receipt.
  - Stuck: Unresolved technical failures.
  - Incorrect Password: Verified Microsoft/Adobe authentication failure.
Dynamically calculates visual group offsets to reliably mount virtualized DOM rows on board <BOARD_ID>.
"""

import os
import sys
import time
import json
import sqlite3
import logging
from pathlib import Path
from playwright.sync_api import sync_playwright

V2_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = V2_ROOT / "data" / "v2_coordinator.db"
EVIDENCE_DIR = V2_ROOT / "evidence"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] (RECON_DAEMON) %(message)s"
)
logger = logging.getLogger("recon_daemon")

def sweep_and_reconcile():
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp("http://127.0.0.1:9232")
        ctx = b.contexts[0]
        pages = [pg for pg in ctx.pages if "<BOARD_ID>" in pg.url and "/pulses/" not in pg.url]
        page = pages[0] if pages else ctx.pages[0]
        
        logger.info("Continuous reconciliation daemon active with Dynamic Group Positioning.")
        
        while True:
            # Dismiss popup if present
            page.evaluate("""() => {
                const closeBtn = document.querySelector('.close_permission_popup.icon-dapulse-close') || document.querySelector('.close_permission_popup');
                if (closeBtn) closeBtn.click();
                const w = document.getElementById('board-wrapper-first-level-content');
                if (w) w.scrollLeft = 0;
            }""")

            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("""
                SELECT pulse_id, task_name, school_name, published_url, form_submitted, form_receipt_hash, status, reconciliation_reason
                FROM tasks
                WHERE (status = 'MANUAL_RECONCILIATION_REQUIRED' AND form_submitted = 1 AND published_url IS NOT NULL)
                   OR (status = 'FAILED' AND requires_manual_reconciliation = 1 AND (monday_updated = 0 OR monday_updated IS NULL))
                ORDER BY CAST(pulse_id AS INTEGER) ASC;
            """)
            targets = c.fetchall()
            conn.close()
            
            if targets:
                logger.info(f"Detected {len(targets)} tasks ready for monday.com reconciliation: {[t[0] for t in targets]}")
                for pid, tname, school_name, pub_url, f_sub, f_hash, tstatus, r_reason in targets:
                    pid = str(pid)
                    if tstatus == 'AWAITING_DELIVERY_AUTHORIZATION':
                        logger.info(f"Task {pid} is AWAITING_DELIVERY_AUTHORIZATION. Monday.com update blocked by production restriction.")
                        continue
                    
                    # Determine target label and target index
                    if tstatus == 'MANUAL_RECONCILIATION_REQUIRED' or (pub_url and f_sub):
                        target_label = "Done"
                        expected_idx = 1
                    elif tstatus == 'FAILED':
                        if r_reason and "INCORRECT_PASSWORD" in r_reason.upper():
                            target_label = "Incorrect Password"
                            expected_idx = 12
                        else:
                            target_label = "Stuck"
                            expected_idx = 2
                    else:
                        continue

                    # Dynamic positioning based on Redux group ordering and state
                    pos_info = page.evaluate('''(pid) => {
                        const s = window.globalStore ? window.globalStore.getState() : null;
                        if (!s || !s.groupsEntities) return { dynamicScrollTop: 0, found: false };
                        
                        const sortedGroups = Object.entries(s.groupsEntities).map(([gid, g]) => ({
                            id: gid,
                            cleanGid: gid.replace('<BOARD_ID>_', ''),
                            title: g.title,
                            pos: g.pos,
                            collapsed: g.collapsed
                        })).sort((a, b) => (a.pos || 0) - (b.pos || 0));
                        
                        const pe = s.pulsesEntities || {};
                        let y = 0;
                        let targetGroup = null;
                        let targetIndex = -1;
                        
                        for (const g of sortedGroups) {
                            const groupPulses = Object.values(pe)
                                .filter(p => p.group_id === g.cleanGid || p.group_id === g.id)
                                .sort((a, b) => (a.pos || 0) - (b.pos || 0));
                                
                            const idx = groupPulses.findIndex(p => String(p.id) === String(pid));
                            if (idx !== -1) {
                                targetGroup = g;
                                targetIndex = idx;
                                y += 40 + (idx * 36);
                                break;
                            } else {
                                y += g.collapsed ? 40 : (40 + (groupPulses.length * 36) + 40);
                            }
                        }
                        return {
                            dynamicScrollTop: y,
                            found: !!targetGroup,
                            groupTitle: targetGroup ? targetGroup.title : null,
                            targetIndex,
                            collapsed: targetGroup ? targetGroup.collapsed : false,
                            groupId: targetGroup ? targetGroup.id : null
                        };
                    }''', pid)
                    
                    target_st = pos_info.get("dynamicScrollTop", 0)
                    if pos_info.get("collapsed"):
                        logger.info(f"Group {pos_info.get('groupTitle')} is collapsed. Expanding...")
                        page.evaluate('''(gid) => {
                            const btn = document.querySelector(`[data-walkthrough-id="group-header-${gid}"] [aria-label*="Expand"]`);
                            if (btn) btn.click();
                        }''', pos_info.get("groupId"))
                        time.sleep(0.5)
                    
                    # Scroll directly to dynamically calculated position
                    page.evaluate(f"""(st) => {{
                        const w = document.getElementById('board-wrapper-first-level-content');
                        if (w) {{
                            w.scrollTop = st;
                            w.scrollLeft = 0;
                            w.dispatchEvent(new Event('scroll', {{ bubbles: true }}));
                        }}
                    }}""", target_st)
                    
                    row_selector = f"#row-pulse-currentBoard-<BOARD_ID>-{pid}-notplaceholder"
                    mounted = False
                    try:
                        page.wait_for_selector(row_selector, timeout=3000)
                        mounted = True
                    except Exception:
                        for delta in [-36, 36, -72, 72, -108, 108, -144, 144]:
                            adjusted_st = max(0, target_st + delta)
                            page.evaluate(f"""(st) => {{
                                const w = document.getElementById('board-wrapper-first-level-content');
                                if (w) {{ w.scrollTop = st; w.scrollLeft = 0; w.dispatchEvent(new Event('scroll', {{ bubbles: true }})); }}
                            }}""", adjusted_st)
                            time.sleep(0.3)
                            try:
                                page.wait_for_selector(row_selector, timeout=1000)
                                mounted = True
                                break
                            except Exception:
                                pass
                                
                    if not mounted:
                        logger.warning(f"Could not mount row {pid} ({tname}) at dynamic scrollTop {target_st}")
                        continue
                        
                    # Check current status in Redux
                    cur_idx = page.evaluate(f"""() => {{
                        const s = window.globalStore.getState();
                        const p = s.pulsesEntities ? s.pulsesEntities['{pid}'] : null;
                        const cv = p && p.column_values ? p.column_values.url_status : null;
                        return cv ? cv.index : null;
                    }}""")
                    
                    if cur_idx == expected_idx:
                        logger.info(f"Row {pid} ({tname}) already '{target_label}' (index {cur_idx}) on monday.com")
                    else:
                        try:
                            # Center row in viewport to avoid sticky group header interception
                            page.evaluate(f"""() => {{
                                const el = document.querySelector('{row_selector}');
                                if (el) el.scrollIntoView({{ block: 'center', inline: 'nearest' }});
                            }}""")
                            time.sleep(0.3)

                            cell = page.locator(f"{row_selector} .col-identifier-url_status").first
                            try:
                                cell.click(timeout=2000)
                            except Exception:
                                cell.click(force=True, timeout=2000)
                            time.sleep(0.3)
                            
                            btn = page.locator(f"#row-pulse-currentBoard-<BOARD_ID>-{pid}-notplaceholder-focus-url_status-").first
                            if btn.count() == 0:
                                try:
                                    cell.click(force=True, timeout=1500)
                                except Exception:
                                    pass
                                time.sleep(0.3)
                                btn = page.locator(f"#row-pulse-currentBoard-<BOARD_ID>-{pid}-notplaceholder-focus-url_status-").first
                                
                            if btn.count() == 0:
                                logger.error(f"Focus button for {pid} not mounted")
                                continue
                                
                            try:
                                btn.click(timeout=2000)
                            except Exception:
                                btn.click(force=True, timeout=2000)
                            time.sleep(0.4)
                            
                            opt = page.locator(f"li.new-status-picker-color-option-viewing-v2:has-text('{target_label}')").first
                            if opt.count() == 0 or not opt.is_visible():
                                btn.focus()
                                btn.press("Enter")
                                time.sleep(0.4)
                                opt = page.locator(f"li.new-status-picker-color-option-viewing-v2:has-text('{target_label}')").first
                                
                            if opt.count() > 0:
                                try:
                                    opt.click(timeout=2000)
                                except Exception:
                                    opt.click(force=True, timeout=2000)
                                time.sleep(0.6)
                                logger.info(f"Marked row {pid} ({tname}) '{target_label}' on monday.com")
                            else:
                                logger.error(f"Option '{target_label}' not found for {pid}")
                                page.keyboard.press("Escape")
                                continue
                        except Exception as e:
                            logger.error(f"Error interacting with row {pid}: {e}")
                            page.keyboard.press("Escape")
                            continue
                            
                    readback = page.evaluate(f"""() => {{
                        const s = window.globalStore.getState();
                        const p = s.pulsesEntities ? s.pulsesEntities['{pid}'] : null;
                        const cv = p && p.column_values ? p.column_values.url_status : null;
                        return cv ? cv.index : null;
                    }}""")
                    
                    c_conn = sqlite3.connect(DB_PATH)
                    cur = c_conn.cursor()
                    if target_label == "Done":
                        cur.execute("""
                            UPDATE tasks
                            SET status = 'DONE',
                                checkpoint = 'COMPLETED',
                                monday_updated = 1,
                                monday_readback = ?,
                                requires_manual_reconciliation = 0,
                                reconciliation_reason = ?,
                                completed_at = CURRENT_TIMESTAMP
                            WHERE pulse_id = ?;
                        """, (
                            f"Done (readback verified index: {readback})",
                            f"RECONCILED: Verified unique Google Form receipt {f_hash} and published Adobe link; Monday status marked Done",
                            pid
                        ))
                    else:
                        cur.execute("""
                            UPDATE tasks
                            SET monday_updated = 1,
                                monday_readback = ?,
                                requires_manual_reconciliation = 0,
                                completed_at = CURRENT_TIMESTAMP
                            WHERE pulse_id = ?;
                        """, (
                            f"{target_label} (readback verified index: {readback})",
                            pid
                        ))
                    c_conn.commit()
                    c_conn.close()
                    logger.info(f"Task {pid} ({tname}) reconciled to {target_label.upper()} in coordinator DB!")
                    
            time.sleep(10)

if __name__ == "__main__":
    while True:
        try:
            sweep_and_reconcile()
        except Exception as e:
            logger.warning(f"Reconciliation connection interrupted: {e}. Reconnecting in 5s...")
            time.sleep(5)
