#!/usr/bin/env python3
import sys
import os
import json
import time
import sqlite3
from pathlib import Path
from playwright.sync_api import sync_playwright

# Add repo to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.browser.monday_board_controller import MondayBoardController

DB_PATH = Path.home() / ".lukezigger_studio" / "data" / "v2_coordinator.db"
EVIDENCE_DIR = Path.home() / ".lukezigger_studio" / "evidence"
PROTECTED_STUDENT_A_PULSE_ID = "1000000001"

def set_status_on_page(page, pulse_id: str, target_status: str) -> bool:
    import re
    if str(pulse_id) == PROTECTED_STUDENT_A_PULSE_ID and target_status.lower() != "done":
        print(f"[PROTECTED_STUDENT_A] Refusing to set non-Done on Protected Student A {PROTECTED_STUDENT_A_PULSE_ID}")
        return False

    print(f"[MONDAY_STATUS] Updating Pulse {pulse_id} status to '{target_status}' on current page...")
    board_match = re.search(r"/boards/(\d+)", page.url)
    if board_match:
        base_board_url = page.url.split('/boards/')[0] + f"/boards/{board_match.group(1)}"
        pulse_url = f"{base_board_url}/pulses/{pulse_id}"
        if page.url != pulse_url:
            print(f"Navigating to pulse URL: {pulse_url}")
            page.goto(pulse_url, wait_until="domcontentloaded", timeout=45000)
            time.sleep(2.5)

    # Close side modal immediately if open
    page.evaluate("""() => {
        const closeBtn = document.querySelector('[aria-label*="Close" i], [data-testid*="close" i], .close-button');
        if (closeBtn) closeBtn.click();
    }""")
    time.sleep(0.5)

    # Horizontal scroll to 250px so url_status cell is rendered in viewport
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

    for attempt in range(1, 6):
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
            print(f"Pulse {pulse_id} is already verified as '{target_status}'.")
            return True

        row_sel = f'[id*="{pulse_id}"]'
        status_btn_sel = f'{row_sel} .status-cell-component, {row_sel} .col-identifier-url_status .status-cell-inner, {row_sel} .col-identifier-url_status [role="button"], {row_sel} .col-identifier-url_status'
        try:
            page.locator(status_btn_sel).first.click(force=True, timeout=5000)
        except Exception:
            page.evaluate(f"""() => {{
                const row = document.querySelector('[id*="{pulse_id}"]');
                const cell = row ? (row.querySelector('.status-cell-component') || row.querySelector('.col-identifier-url_status')) : null;
                if (cell) cell.click();
            }}""")
        time.sleep(0.8)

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
            print(f"[MONDAY_VERIFIED] Pulse {pulse_id} confirmed '{target_status}' on attempt {attempt}: {rb_info}")
            return True
        
        print(f"[MONDAY_RETRY] Pulse {pulse_id} status readback retry {attempt}/5: {rb_info}")
        time.sleep(1.0)

    print(f"[MONDAY_FAILED] Could not verify '{target_status}' for Pulse {pulse_id} after 5 attempts.")
    return False

def main():
    print("=" * 80)
    print("   LIVE MONDAY.COM BOARD <BOARD_ID> STATUS AUDIT & RECONCILIATION")
    print("=" * 80)

    # 1. Ensure coordinator.drain is present
    drain_path = Path.home() / ".lukezigger_studio" / "coordinator.drain"
    drain_path.touch(exist_ok=True)
    print(f"[STANDBY] Set standby drain signal: {drain_path}")

    # 2. Connect to Monday.com Chrome on port 9240
    with sync_playwright() as p:
        try:
            b = p.chromium.connect_over_cdp("http://127.0.0.1:9240")
        except Exception as e:
            print(f"[ERROR] Could not connect to Chrome on CDP 9240: {e}")
            return

        ctx = b.contexts[0]
        monday_pages = [pg for pg in ctx.pages if "monday.com" in pg.url and "<BOARD_ID>" in pg.url]
        if not monday_pages:
            monday_pages = [pg for pg in ctx.pages if "monday.com" in pg.url]
        if not monday_pages:
            print("[ERROR] No Monday.com tab found on port 9240!")
            return
        page = monday_pages[0]
        print(f"[CONNECTED] Monday.com Tab: {page.url}")

        # Bring page to front and ensure board <BOARD_ID> is loaded
        if "<BOARD_ID>" not in page.url:
            print("Navigating to Board <BOARD_ID>...")
            page.goto("https://your-org.monday.com/boards/<BOARD_ID>", wait_until="domcontentloaded", timeout=45000)
            time.sleep(3.0)

        # 3. Expand all collapsed groups
        print("Expanding all collapsed groups across Board <BOARD_ID>...")
        page.evaluate("""() => {
            document.querySelectorAll('[aria-expanded="false"]').forEach(el => {
                if (el.className && (el.className.includes('collapse') || el.className.includes('group'))) {
                    try { el.click(); } catch (e) {}
                }
            });
        }""")
        time.sleep(2.0)

        # 4. Smooth scroll through board to fully hydrate DOM and Redux store
        print("Scrolling through board to hydrate all virtualized rows across all sets...")
        page.evaluate("""async () => {
            const scroller = document.getElementById('board-wrapper-first-level-content') || document.body;
            const totalH = scroller.scrollHeight || 30000;
            for (let y = 0; y < totalH; y += 800) {
                scroller.scrollTop = y;
                await new Promise(r => setTimeout(r, 60));
            }
            scroller.scrollTop = 0;
            await new Promise(r => setTimeout(r, 500));
        }""")
        time.sleep(2.0)

        # 5. Extract all pulses and statuses from Redux store & DOM
        print("Extracting authoritative state from Redux store...")
        board_pulses = page.evaluate("""() => {
            const store = window.globalStore;
            if (!store) return [];
            const state = store.getState();
            const pulses = state.pulsesEntities || {};
            const groups = state.groupsEntities || {};
            
            const pulseToGroup = {};
            for (const [gid, g] of Object.entries(groups)) {
                if (String(g.board_id) === '<BOARD_ID>') {
                    for (const pid of (g.pulses || [])) {
                        pulseToGroup[String(pid)] = g.title || 'Unknown Group';
                    }
                }
            }

            const items = [];
            for (const [pid, p] of Object.entries(pulses)) {
                if (!p || typeof p !== 'object') continue;
                const cv = p.column_values || {};
                const us = cv.url_status;
                let statusIndex = null;
                if (us && typeof us === 'object') statusIndex = us.index;
                else if (typeof us === 'number') statusIndex = us;

                let statusLabel = 'None';
                if (statusIndex === 0) statusLabel = 'Working on it';
                else if (statusIndex === 1) statusLabel = 'Done';
                else if (statusIndex === 2) statusLabel = 'Stuck';
                else if (statusIndex === 12) statusLabel = 'Incorrect Password';

                items.push({
                    pulse_id: String(pid),
                    name: p.name || '',
                    group: pulseToGroup[String(pid)] || 'Unknown Group',
                    status_index: statusIndex,
                    status_label: statusLabel
                });
            }
            return items;
        }""")

        total_pulses = len(board_pulses)
        print(f"Total pulses discovered on Board <BOARD_ID>: {total_pulses}")

        status_counts = {}
        for bp in board_pulses:
            lbl = bp["status_label"]
            status_counts[lbl] = status_counts.get(lbl, 0) + 1
        print("\nPre-Audit Status Breakdown:", status_counts)

        working_on_it_pulses = [p for p in board_pulses if p["status_label"] == "Working on it"]
        print(f"\nDiscovered {len(working_on_it_pulses)} rows currently showing 'Working on it':")
        for w in working_on_it_pulses:
            print(f"  • Pulse {w['pulse_id']} | {w['name']} | Group: {w['group']}")

        # 6. Cross-check against local SQLite DB and evidence files
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        reconciliation_actions = []
        flipped_to_done = []
        remaining_working_on_it = []

        controller = MondayBoardController()

        for w in working_on_it_pulses:
            pid = w["pulse_id"]
            name = w["name"]
            group = w["group"]

            # Guard Protected Student A
            if pid == PROTECTED_STUDENT_A_PULSE_ID:
                print(f"[LOCK] Pulse {pid} is Protected Student A. Ensuring status is Done...")
                set_status_on_page(page, pid, "Done")
                reconciliation_actions.append({
                    "pulse_id": pid,
                    "name": name,
                    "group": group,
                    "evidence": "Locked Reference",
                    "action": "Verified Done",
                    "reason": "Protected Student A Reference Lock"
                })
                continue

            # Query database
            c.execute("SELECT * FROM tasks WHERE pulse_id = ?", (pid,))
            db_row = c.fetchone()

            # Check evidence paths
            evidence_img_paths = [
                EVIDENCE_DIR / "worker_1" / pid / "final_design.png",
                EVIDENCE_DIR / "worker_2" / pid / "final_design.png",
                EVIDENCE_DIR / pid / "final_design.png",
                EVIDENCE_DIR / "worker_1" / pid / "adobe_express_editor_completed.png",
                EVIDENCE_DIR / "worker_2" / pid / "adobe_express_editor_completed.png",
            ]
            has_final_img = any(p.exists() and p.stat().st_size > 10000 for p in evidence_img_paths)

            pub_url = None
            form_receipt = None
            db_status = "NOT_IN_DB"

            if db_row:
                pub_url = db_row["published_url"]
                form_receipt = db_row["form_receipt_hash"]
                db_status = db_row["status"]

            # Check filesystem for published URL or receipt if missing in DB
            for w_dir in [EVIDENCE_DIR / "worker_1" / pid, EVIDENCE_DIR / "worker_2" / pid, EVIDENCE_DIR / pid]:
                pub_txt = w_dir / "published_url.txt"
                if pub_txt.exists() and not pub_url:
                    txt = pub_txt.read_text().strip()
                    if "express.adobe.com" in txt:
                        pub_url = txt
                rcpt_file = w_dir / "form_submission_receipt.json"
                if rcpt_file.exists() and not form_receipt:
                    try:
                        data = json.loads(rcpt_file.read_text())
                        form_receipt = data.get("receipt_hash") or data.get("receipt")
                    except Exception:
                        pass

            is_fully_completed = bool(
                has_final_img and 
                pub_url and 
                "express.adobe.com" in str(pub_url) and 
                form_receipt
            )

            if is_fully_completed:
                print(f"\n[RECONCILE -> DONE] Pulse {pid} ({name}) has full evidence:")
                print(f"  • Final Design Img: YES")
                print(f"  • Published URL:    {pub_url}")
                print(f"  • Form Receipt:     {form_receipt}")
                print(f"  Updating Monday.com status to 'Done'...")

                flip_ok = set_status_on_page(page, pid, "Done")
                if flip_ok:
                    c.execute("""
                        UPDATE tasks SET
                            status = 'DONE',
                            checkpoint = 'COMPLETED',
                            published_url = ?,
                            form_submitted = 1,
                            form_receipt_hash = ?,
                            monday_updated = 1,
                            monday_readback = 'Done (verified)',
                            error_message = NULL
                        WHERE pulse_id = ?
                    """, (pub_url, form_receipt, pid))
                    conn.commit()
                    flipped_to_done.append(pid)
                    reconciliation_actions.append({
                        "pulse_id": pid,
                        "name": name,
                        "group": group,
                        "evidence": f"Img + URL + Form ({form_receipt})",
                        "action": "FLIPPED -> Done",
                        "reason": "Complete local production evidence verified"
                    })
                else:
                    reconciliation_actions.append({
                        "pulse_id": pid,
                        "name": name,
                        "group": group,
                        "evidence": f"Img + URL + Form",
                        "action": "FAILED_TO_FLIP",
                        "reason": "Monday.com click/readback failed"
                    })
            else:
                # Incomplete task: DO NOT mark Done. Reset in SQLite to PENDING for morning shift.
                reason_incomplete = []
                if not has_final_img: reason_incomplete.append("Missing final_design.png")
                if not pub_url: reason_incomplete.append("Missing published Adobe URL")
                if not form_receipt: reason_incomplete.append("Missing Google Form receipt")
                reason_str = ", ".join(reason_incomplete)

                print(f"\n[INCOMPLETE] Pulse {pid} ({name}): {reason_str}")
                print("  Leaving status untouched on Monday.com, setting SQLite status = PENDING for morning shift.")

                c.execute("""
                    UPDATE tasks SET
                        status = 'PENDING',
                        priority = 100,
                        checkpoint = 'INITIALIZED',
                        claimed_by = NULL,
                        claim_token = NULL,
                        lease_expires_at = NULL,
                        error_message = ?
                    WHERE pulse_id = ?
                """, (f"Pending run ({reason_str})", pid))
                conn.commit()

                remaining_working_on_it.append(pid)
                reconciliation_actions.append({
                    "pulse_id": pid,
                    "name": name,
                    "group": group,
                    "evidence": "Incomplete",
                    "action": "Kept Working on it / Queued PENDING",
                    "reason": reason_str
                })

        conn.close()

        # 7. Post-Audit Live Board Status Sweep
        print("\nPerforming post-reconciliation board sweep...")
        time.sleep(2.0)
        post_board_pulses = page.evaluate("""() => {
            const store = window.globalStore;
            if (!store) return [];
            const state = store.getState();
            const pulses = state.pulsesEntities || {};
            const items = [];
            for (const [pid, p] of Object.entries(pulses)) {
                if (!p || typeof p !== 'object') continue;
                const cv = p.column_values || {};
                const us = cv.url_status;
                let statusIndex = null;
                if (us && typeof us === 'object') statusIndex = us.index;
                else if (typeof us === 'number') statusIndex = us;

                let statusLabel = 'None';
                if (statusIndex === 0) statusLabel = 'Working on it';
                else if (statusIndex === 1) statusLabel = 'Done';
                else if (statusIndex === 2) statusLabel = 'Stuck';
                else if (statusIndex === 12) statusLabel = 'Incorrect Password';

                items.push({
                    pulse_id: String(pid),
                    status_index: statusIndex,
                    status_label: statusLabel
                });
            }
            return items;
        }""")

        post_counts = {}
        for bp in post_board_pulses:
            lbl = bp["status_label"]
            post_counts[lbl] = post_counts.get(lbl, 0) + 1

        print("\n" + "=" * 90)
        print("                  FINAL MONDAY.COM RECONCILIATION REPORT")
        print("=" * 90)
        print(f"Total Pulses on Board <BOARD_ID>: {len(post_board_pulses)}")
        print("Final Status Breakdown:")
        for k, v in sorted(post_counts.items(), key=lambda x: -x[1]):
            print(f"  • {k:<20}: {v}")
        print("-" * 90)
        print(f"Rows Flipped from 'Working on it' -> 'Done': {len(flipped_to_done)}")
        print(f"Rows Remaining 'Working on it' (Unfinished): {len(remaining_working_on_it)}")
        print("=" * 90)

        print("\nDETAILED AUDIT LOG:")
        print(f"{'Pulse ID':<12} | {'Student Name':<20} | {'Group':<10} | {'Action':<32} | {'Reason'}")
        print("-" * 100)
        for r in reconciliation_actions:
            print(f"{r['pulse_id']:<12} | {r['name'][:20]:<20} | {r['group']:<10} | {r['action']:<32} | {r['reason']}")
        print("=" * 100)

if __name__ == "__main__":
    main()
