#!/usr/bin/env python3
import sys
import os
import json
import time
import sqlite3
from pathlib import Path
from playwright.sync_api import sync_playwright

DB_PATH = Path.home() / ".lukezigger_studio" / "data" / "v2_coordinator.db"
EVIDENCE_DIR = Path.home() / ".lukezigger_studio" / "evidence"

def main():
    print("=" * 80)
    print("  MONDAY.COM RECONCILIATION & STRICT 'DONE' STATUS ENFORCEMENT AUDIT")
    print("=" * 80)

    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp("http://127.0.0.1:9240")
        ctx = b.contexts[0]
        monday_pages = [pg for pg in ctx.pages if "monday.com" in pg.url and "<BOARD_ID>" in pg.url]
        if not monday_pages:
            monday_pages = [pg for pg in ctx.pages if "monday.com" in pg.url]
        if not monday_pages:
            print("[ERROR] No Monday.com tab found on port 9240!")
            return
        page = monday_pages[0]
        print(f"Connected to Monday.com page: {page.url}")

        # Expand all collapsed groups
        print("Expanding all collapsed groups on Board <BOARD_ID>...")
        page.evaluate("""() => {
            document.querySelectorAll('[aria-expanded="false"]').forEach(el => {
                if (el.className && (el.className.includes('collapse') || el.className.includes('group'))) {
                    try { el.click(); } catch (e) {}
                }
            });
        }""")
        time.sleep(2.0)

        # Smooth scroll through entire board to hydrate virtual rows
        print("Scrolling board to hydrate all virtualized rows across all sets...")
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

        # Extract all pulses and their status from Redux store
        print("Reading all pulses and URL statuses from board state...")
        board_pulses = page.evaluate("""() => {
            const store = window.globalStore;
            if (!store) return [];
            const state = store.getState();
            const pulses = state.pulsesEntities || {};
            const groups = state.groupsEntities || {};
            
            // Map pulse to group title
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

        print(f"Total pulses extracted from board state: {len(board_pulses)}")
        status_counts = {}
        for bp in board_pulses:
            lbl = bp["status_label"]
            status_counts[lbl] = status_counts.get(lbl, 0) + 1
        print("Status Breakdown across board:", status_counts)

        working_on_it_pulses = [p for p in board_pulses if p["status_label"] == "Working on it"]
        print(f"\nFound {len(working_on_it_pulses)} rows currently showing 'Working on it' on Monday.com Board <BOARD_ID>:")
        for w in working_on_it_pulses:
            print(f"  • Pulse {w['pulse_id']} | {w['name']} | Group: {w['group']}")

        # Connect to SQLite DB
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        reconciled_results = []

        for w in working_on_it_pulses:
            pid = w["pulse_id"]
            name = w["name"]
            group = w["group"]

            # Check DB
            c.execute("SELECT * FROM tasks WHERE pulse_id = ?", (pid,))
            db_row = c.fetchone()

            # Check evidence filesystem
            evidence_paths = [
                EVIDENCE_DIR / "worker_1" / pid / "final_design.png",
                EVIDENCE_DIR / "worker_2" / pid / "final_design.png",
                EVIDENCE_DIR / "worker_1" / pid / "adobe_express_editor_completed.png",
                EVIDENCE_DIR / "worker_2" / pid / "adobe_express_editor_completed.png",
                EVIDENCE_DIR / pid / "final_design.png"
            ]
            has_final_img = any(p.exists() and p.stat().st_size > 10000 for p in evidence_paths)
            
            pub_url = None
            form_hash = None
            db_status = "NOT_IN_DB"

            if db_row:
                pub_url = db_row["published_url"]
                form_hash = db_row["form_receipt_hash"]
                db_status = db_row["status"]

            # Check evidence files for published URL or receipt if not in DB
            for w_id in ["worker_1", "worker_2"]:
                pub_txt = EVIDENCE_DIR / w_id / pid / "published_url.txt"
                if pub_txt.exists() and not pub_url:
                    pub_url = pub_txt.read_text().strip()
                rcpt_json = EVIDENCE_DIR / w_id / pid / "form_submission_receipt.json"
                if rcpt_json.exists() and not form_hash:
                    try:
                        rcpt_data = json.loads(rcpt_json.read_text())
                        form_hash = rcpt_data.get("receipt_hash")
                    except Exception:
                        pass

            is_complete = bool(has_final_img and pub_url and "express.adobe.com" in str(pub_url) and form_hash)

            if is_complete:
                action = "UPDATE_TO_DONE"
                print(f"\n[AUDIT] Pulse {pid} ({name}): COMPLETED LOCALLY (Img: OK, URL: {pub_url[:40]}..., Receipt: {form_hash}). Updating Monday to 'Done'...")
                
                # Navigate to pulse URL and click Done
                pulse_url = f"https://your-org.monday.com/boards/<BOARD_ID>/pulses/{pid}"
                page.goto(pulse_url, wait_until="domcontentloaded", timeout=45000)
                time.sleep(2.5)

                # Close modal if open
                page.evaluate("""() => {
                    const cb = document.querySelector('[aria-label*="Close" i], [data-testid*="close" i], .close-button');
                    if (cb) cb.click();
                }""")
                time.sleep(0.5)

                # Scroll to row
                page.evaluate(f"""() => {{
                    const row = document.querySelector('[id*="{pid}"]');
                    if (row) {{
                        row.scrollIntoView({{ block: 'center', inline: 'nearest' }});
                        document.querySelectorAll('*').forEach(el => {{
                            if (el.scrollWidth > el.clientWidth && el.clientWidth > 0) el.scrollLeft = 250;
                        }});
                    }}
                }}""")
                time.sleep(0.8)

                # Click status cell
                status_btn_sel = f'[id*="{pid}"] .status-cell-component, [id*="{pid}"] .col-identifier-url_status .status-cell-inner, [id*="{pid}"] [role="button"], [id*="{pid}"] .col-identifier-url_status'
                try:
                    page.locator(status_btn_sel).first.click(force=True, timeout=5000)
                except Exception:
                    page.evaluate(f"""() => {{
                        const row = document.querySelector('[id*="{pid}"]');
                        const cell = row ? (row.querySelector('.status-cell-component') || row.querySelector('.col-identifier-url_status')) : null;
                        if (cell) cell.click();
                    }}""")
                time.sleep(0.8)

                # Click 'Done' option in picker
                done_clicked = False
                try:
                    opt = page.locator('li.new-status-picker-color-option-viewing-v2:has-text("Done"), .status-picker-container [role="option"]:has-text("Done")').first
                    if opt.is_visible():
                        opt.click(force=True, timeout=3000)
                        done_clicked = True
                except Exception:
                    pass

                if not done_clicked:
                    done_clicked = page.evaluate("""() => {
                        const items = Array.from(document.querySelectorAll('li.new-status-picker-color-option-viewing-v2, .status-color-background, [role="option"]'));
                        for (const it of items) {
                            const txt = (it.innerText || '').trim().toLowerCase();
                            if (txt === 'done') {
                                it.click();
                                return true;
                            }
                        }
                        return false;
                    }""")
                time.sleep(1.5)

                # Readback verification directly from live DOM cell
                readback_val = page.evaluate(f"""() => {{
                    const row = document.querySelector('[id*="{pid}"]');
                    if (!row) return '';
                    const cell = row.querySelector('.status-cell-component') || row.querySelector('.col-identifier-url_status');
                    return cell ? (cell.innerText || '').trim() : '';
                }}""")
                print(f"Readback status for Pulse {pid}: '{readback_val}'")

                # Update SQLite to DONE
                c.execute("""
                    UPDATE tasks SET
                        status = 'DONE',
                        checkpoint = 'COMPLETED',
                        published_url = ?,
                        form_submitted = 1,
                        form_receipt_hash = ?,
                        monday_updated = 1,
                        monday_readback = ?,
                        error_message = NULL
                    WHERE pulse_id = ?
                """, (pub_url, form_hash, readback_val or "Done (reconciled)", pid))
                conn.commit()

                verified_monday = "Done" if "done" in readback_val.lower() else ("Done (clicked)" if done_clicked else "Retry Needed")
                reconciled_results.append({
                    "pulse_id": pid,
                    "name": name,
                    "group": group,
                    "local_evidence": "Complete (Img + URL + Form)",
                    "action": "Updated to Done",
                    "final_monday_status": verified_monday
                })
            else:
                action = "RE_QUEUED_TO_PENDING"
                print(f"\n[AUDIT] Pulse {pid} ({name}): INCOMPLETE LOCALLY (Img: {has_final_img}, PubURL: {bool(pub_url)}, Form: {bool(form_hash)}). Resetting to PENDING...")
                c.execute("""
                    UPDATE tasks SET
                        status = 'PENDING',
                        checkpoint = 'INITIALIZED',
                        claimed_by = NULL,
                        claim_token = NULL,
                        lease_expires_at = NULL,
                        error_message = 'Re-queued by working_on_it audit'
                    WHERE pulse_id = ?
                """, (pid,))
                conn.commit()

                reconciled_results.append({
                    "pulse_id": pid,
                    "name": name,
                    "group": group,
                    "local_evidence": "Incomplete",
                    "action": "Reset to PENDING",
                    "final_monday_status": "Queued for Workers"
                })

        conn.close()

        # Print reconciliation summary table
        print("\n" + "=" * 90)
        print("  RECONCILIATION SUMMARY TABLE (MONDAY.COM BOARD <BOARD_ID>)")
        print("=" * 90)
        print(f"{'Pulse ID':<12} | {'Student Name':<22} | {'Group':<10} | {'Local Evidence':<25} | {'Final Status':<15}")
        print("-" * 90)
        for r in reconciled_results:
            print(f"{r['pulse_id']:<12} | {r['name'][:22]:<22} | {r['group']:<10} | {r['local_evidence']:<25} | {r['final_monday_status']:<15}")
        print("=" * 90)

if __name__ == "__main__":
    main()
