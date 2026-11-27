"""
Live Monday.com Board Synchronizer and Ghost Row Purger
Authoritative synchronization between live Monday.com Board <BOARD_ID> and local v2_coordinator.db.
Prevents phantom task claims and guarantees workers only process tasks physically present on the board.
"""

import os
import sys
import json
import sqlite3
import logging
from pathlib import Path
from typing import Set, Dict, Any, Optional

from playwright.sync_api import sync_playwright

from src.utils.paths import APP_ROOT, DATA_DIR, DB_PATH
from src.browser.monday_session import MONDAY_CDP_PORT, load_app_config

logger = logging.getLogger("MondaySync")


def fetch_live_board_pulse_ids(
    cdp_port: int = MONDAY_CDP_PORT,
    board_id: Optional[str] = None
) -> Set[str]:
    """
    Connects to the persistent Monday.com Chrome session on cdp_port,
    scrolls the board to hydrate all virtualized groups (SET 393, SET 394, SET 164, SET 378, SET 407, etc.),
    and extracts the authoritative set of live pulse IDs.
    """
    cfg = load_app_config()
    target_board_id = str(board_id or cfg.get("locked_board_id") or "<BOARD_ID>")
    logger.info(f"[MONDAY_SYNC] Fetching authoritative live pulses for Board {target_board_id} on port {cdp_port}...")

    live_ids: Set[str] = set()

    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
        ctx = b.contexts[0]
        page = None
        for pg in ctx.pages:
            if "monday.com" in pg.url and f"boards/{target_board_id}" in pg.url:
                page = pg
                break
        if not page:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if f"boards/{target_board_id}" not in page.url:
                page.goto(f"https://your-org.monday.com/boards/{target_board_id}", wait_until="domcontentloaded", timeout=45000)

        # Scroll board container to hydrate all virtualized rows
        harvest_js = """async () => {
            const scroller = document.getElementById('board-wrapper-first-level-content') || document.body;
            const collected = new Set();
            const totalH = scroller.scrollHeight || 30000;
            const step = 800;

            function scan() {
                document.querySelectorAll('[data-testid^="item-"], [id^="row-pulse-"]').forEach(el => {
                    const testId = el.getAttribute('data-testid') || '';
                    const m1 = testId.match(/item-(\\d+)/);
                    if (m1) collected.add(m1[1]);

                    const id = el.id || '';
                    const m2 = id.match(/(\\d{8,12})/);
                    if (m2) collected.add(m2[1]);
                });

                document.querySelectorAll('.collapse-group-toggle-component, [data-testid="collapse-group-toggle"]').forEach(btn => {
                    const isCollapsed = btn.getAttribute('aria-expanded') === 'false';
                    if (isCollapsed) {
                        try { btn.click(); } catch (e) {}
                    }
                });
            }

            scan();
            for (let y = 0; y < totalH; y += step) {
                scroller.scrollTop = y;
                await new Promise(r => setTimeout(r, 80));
                scan();
            }

            scroller.scrollTop = 0;
            await new Promise(r => setTimeout(r, 200));
            scan();

            // Also read all pulses currently held in Redux store
            if (window.globalStore) {
                const state = window.globalStore.getState();
                if (state && state.pulsesEntities) {
                    for (let pid in state.pulsesEntities) {
                        if (pid && pid !== 'null' && pid !== 'undefined') {
                            collected.add(String(pid));
                        }
                    }
                }
            }

            return Array.from(collected);
        }"""

        raw_ids = page.evaluate(harvest_js)
        for rid in raw_ids:
            s_id = str(rid).strip()
            if s_id.isdigit() and s_id != target_board_id:
                live_ids.add(s_id)

    logger.info(f"[MONDAY_SYNC] Discovered {len(live_ids)} live Pulse IDs on Board {target_board_id}.")
    return live_ids


def purge_ghost_tasks(
    live_pulse_ids: Set[str],
    db_paths: Optional[list[Path]] = None
) -> Dict[str, Any]:
    """
    Marks any local SQLite rows whose pulse_id is NOT on the live board as 'SKIPPED_NOT_ON_BOARD'.
    Syncs across both ~/.lukezigger_studio/data/v2_coordinator.db and ./data/v2_coordinator.db.
    """
    if not db_paths:
        db_paths = [
            Path.home() / ".lukezigger_studio" / "data" / "v2_coordinator.db",
            APP_ROOT / "data" / "v2_coordinator.db"
        ]

    report = {
        "live_board_pulses": len(live_pulse_ids),
        "databases_synced": []
    }

    for db_p in db_paths:
        if not db_p.exists():
            continue

        conn = sqlite3.connect(str(db_p))
        c = conn.cursor()

        # Check total rows
        c.execute("SELECT COUNT(*) FROM tasks")
        total_rows = c.fetchone()[0]

        # Find rows not on the board
        c.execute("SELECT pulse_id, status FROM tasks")
        all_rows = c.fetchall()

        ghost_pids = [r[0] for r in all_rows if str(r[0]) not in live_pulse_ids]
        ghost_pending = [r[0] for r in all_rows if str(r[0]) not in live_pulse_ids and r[1] == "PENDING"]
        valid_rows = [r[0] for r in all_rows if str(r[0]) in live_pulse_ids]

        # Update ghost pending tasks to SKIPPED_NOT_ON_BOARD
        if ghost_pids:
            # Mark ghost tasks
            for pid in ghost_pids:
                c.execute("""
                    UPDATE tasks
                    SET status = 'SKIPPED_NOT_ON_BOARD',
                        error_message = 'Purged: Pulse ID does not exist on live Monday.com board <BOARD_ID>'
                    WHERE pulse_id = ? AND status = 'PENDING'
                """, (pid,))

        conn.commit()

        # Check remaining pending live tasks
        c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'PENDING'")
        remaining_pending = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'DONE'")
        completed_done = c.fetchone()[0]

        conn.close()

        db_stat = {
            "path": str(db_p),
            "total_rows": total_rows,
            "matching_live_rows": len(valid_rows),
            "total_ghost_rows": len(ghost_pids),
            "ghost_pending_purged": len(ghost_pending),
            "remaining_pending_live": remaining_pending,
            "completed_done": completed_done
        }
        report["databases_synced"].append(db_stat)

    return report


def main():
    print("=" * 80)
    print("       LUKEZIGGER AI — MONDAY.COM LIVE BOARD SYNC & GHOST PURGE       ")
    print("=" * 80)

    try:
        live_ids = fetch_live_board_pulse_ids()
        print(f"✓ Authoritative Live Pulses Found on Board <BOARD_ID>: {len(live_ids)}")
        report = purge_ghost_tasks(live_ids)

        print("\n" + "=" * 80)
        print("                        LIVE BOARD AUDIT REPORT                        ")
        print("=" * 80)
        for stat in report["databases_synced"]:
            print(f"• Database Path:              {stat['path']}")
            print(f"• Total Rows in SQLite:       {stat['total_rows']}")
            print(f"• Matching Live Board Rows:   {stat['matching_live_rows']}")
            print(f"• Phantom / Ghost Rows Total: {stat['total_ghost_rows']}")
            print(f"• Ghost PENDING Rows Purged:  {stat['ghost_pending_purged']} (marked SKIPPED_NOT_ON_BOARD)")
            print(f"• Active Live PENDING Rows:   {stat['remaining_pending_live']}")
            print(f"• Verified Completed (DONE):  {stat['completed_done']}")
            print("-" * 80)

        print(">>> LIVE BOARD SYNC COMPLETE: GHOST TASKS PURGED SUCCESSFULLY <<<")
        print("=" * 80)

    except Exception as e:
        print(f"[ERROR] Live board sync failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
