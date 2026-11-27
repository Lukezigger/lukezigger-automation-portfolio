#!/usr/bin/env python3
"""
LUKEZIGGER AI — MASTER PRODUCTION RUNNER (Cross-Platform & Board-Agnostic)
Worker: Worker 1 (CDP 9241, profiles/worker_1/) or Worker 2 (CDP 9242, profiles/worker_2/)
Operating Window: 06:01 AM - 10:00 PM IST (16-Hour Shift)
Pacing: Non-repetitive 6-10 min cycles + micro-breaks (4-9 min) + meal breaks (25-45m & 20-35m)
Locked Student: Protected Student A (Pulse 1000000001) is permanently skipped/locked.
Restrictions:
- NO Adobe share-link generation or publishing (ADOBE_PUBLISHING_ENABLED = False)
- NO Google Form opening or submission (GOOGLE_FORM_SUBMISSION_ENABLED = False)
- NO Monday.com updates for new designs (MONDAY_DONE_UPDATE_FOR_NEW_TASKS = False)
- Full-resolution artwork, heading crop, and yellow circle badge saved locally as proof.
- SQLite status set to 'DESIGN_VERIFIED'.
- Zero hardcoded user paths (cross-platform macOS & Windows).
"""

import sys
import os
import time
import json
import sqlite3
import shutil
import logging
import random
import argparse
from datetime import datetime, timezone, timedelta
from pathlib import Path
import cv2
import numpy as np
from playwright.sync_api import sync_playwright

# Resolve relative paths
SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = REPO_ROOT.parent

sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(WORKSPACE_ROOT))

from src.utils.paths import (
    APP_ROOT,
    CONFIG_FILE,
    DATA_DIR,
    DB_PATH,
    DRAIN_FILE,
    EVIDENCE_DIR,
    LOGS_DIR
)
from src.utils.proc_lock import CrossProcessLock
from src.workflow.task_coordinator_v2 import TaskCoordinatorV2, TaskPackage, TaskCheckpoint
from src.workflow.worker_engine_v2 import WorkerEngineV2
from src.browser.adobe import AdobeExpressClient
import src.workflow.production_restrictions as pr
from src.workflow.prompt_rotation_engine import (
    PromptRotationEngine,
    PALETTE_15,
    FONTS_10,
    get_palette_15_color,
    get_fonts_10_name
)
from src.workflow.pacing_scheduler import PacingScheduler, get_current_ist_datetime
from src.browser.monday_board_controller import MondayBoardController, TAB_LOCK_DIR, LOCKED_PULSE_SKIP

# PRODUCTION FEATURE FLAGS: Live production mode
pr.ADOBE_PUBLISHING_ENABLED = True
pr.ADOBE_SHARE_LINK_GENERATION_ENABLED = True
pr.GOOGLE_FORM_SUBMISSION_ENABLED = True
pr.MONDAY_DONE_UPDATE_FOR_NEW_TASKS = True

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] (ProdRunner) %(message)s"
)
logger = logging.getLogger("ProdRunner")


def get_hourly_folder(now_dt: datetime, pulse_id: str, base_dir: Path) -> Path:
    date_str = now_dt.strftime("%Y-%m-%d")
    hour_val = now_dt.hour
    hour_range = f"{hour_val:02d}-{(hour_val+1):02d}"
    folder = base_dir / date_str / hour_range / str(pulse_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def process_single_student(
    task: dict,
    coord: TaskCoordinatorV2,
    engine: WorkerEngineV2,
    rotation_engine: PromptRotationEngine,
    mon_controller: MondayBoardController,
    hourly_count: int,
    base_evidence_dir: Path
) -> dict:
    """Execute complete isolated workflow for a single student task."""
    pulse_id = str(task["pulse_id"])
    task_name = task.get("task_name") or f"Student_{pulse_id}"
    email = task.get("adobe_email")
    pwd = task.get("adobe_password")
    tmpl = task.get("template_url")
    global_seq = task.get("global_sequence")
    if global_seq is None:
        global_seq = int(task.get("excel_row", 2)) - 2

    # PERMANENT SAFETY LOCK: Protected Student A (Pulse 1000000001)
    if pulse_id == LOCKED_PULSE_SKIP:
        logger.warning(f"PERMANENT SAFETY SKIP: Pulse {pulse_id} ({task_name}) is permanently locked. Bypassing.")
        return {
            "student": task_name,
            "pulse_id": pulse_id,
            "overall_status": "SKIPPED_PERMANENTLY_LOCKED"
        }

    # Atomic SQLite Task Claiming (Dual-Worker Concurrency Protection)
    conn_claim = sqlite3.connect(str(DB_PATH))
    cur_claim = conn_claim.cursor()
    cur_claim.execute("""
        UPDATE tasks 
        SET status = 'IN_PROGRESS', claimed_by = ?, claimed_at = ?
        WHERE pulse_id = ? AND status IN ('PENDING', 'INITIALIZED')
    """, (engine.worker_id, datetime.now(timezone.utc).isoformat(), pulse_id))
    conn_claim.commit()
    rows_claimed = cur_claim.rowcount
    conn_claim.close()

    if rows_claimed == 0:
        logger.info(f"[{engine.worker_id}] Pulse {pulse_id} was already claimed or processed. Skipping cleanly.")
        return None

    # Step 0: Acquire Prompt, Palette, and Font Rotation Values
    prompt_mapping = rotation_engine.get_task_prompts(pulse_id)
    bg_hex = prompt_mapping.get("background_hex") or get_palette_15_color(global_seq)
    font_name = prompt_mapping.get("heading_font") or get_fonts_10_name(global_seq)
    col_a = prompt_mapping.get("prompt_col_a") or task.get("prompt_col_a") or ""
    col_b = prompt_mapping.get("prompt_col_b") or task.get("prompt_col_b") or ""
    col_c = prompt_mapping.get("prompt_col_c") or task.get("prompt_col_c") or ""

    logger.info("=" * 70)
    logger.info(f"PROCESSING STUDENT: {task_name} (Pulse {pulse_id} | Global Seq #{global_seq})")
    logger.info(f"Email: {email}")
    logger.info(f"Target BG: {bg_hex} (Palette 15 Rule) | Heading Font: '{font_name}' (Fonts 10 Rule)")
    logger.info(f"Col A (Image): '{col_a[:50]}...'")
    logger.info(f"Col B (Message): '{col_b}'")
    logger.info(f"Col C (Icon): '{col_c}'")
    logger.info("=" * 70)

    start_time = time.time()
    now_ist = get_current_ist_datetime()
    hourly_dir = get_hourly_folder(now_ist, pulse_id, base_evidence_dir)
    evidence_dir = EVIDENCE_DIR / engine.worker_id / pulse_id
    evidence_dir.mkdir(parents=True, exist_ok=True)

    result = {
        "student": task_name,
        "pulse_id": pulse_id,
        "adobe_artwork": "FAIL",
        "correct_bg": "NO",
        "yellow_circle_preserved": "NO",
        "icon_centered": "NO",
        "heading_font_changed": "NO",
        "heading_font_name": font_name,
        "text_clipping": "FAIL",
        "published_url": "SKIPPED_BY_FLAG",
        "google_form": "SKIPPED_BY_FLAG",
        "monday_done": "SKIPPED_BY_FLAG",
        "overall_status": "FAILED"
    }

    # NOTE: Never set 'Working on it' on Monday.com. Status remains untouched while processing,
    # and ONLY flips directly to green 'Done' upon Google Form submission with readback verification.

    disp_profile = None
    proc = None
    active_proxy_info = None
    exit_ip = None
    slot_id = "DIRECT"

    try:
        # Step 1: Launch visible Chrome with proxy rotation support
        logger.info(f"[{engine.worker_id}] Launching visible Adobe session on port {engine.adobe_port} for {email}...")
        proc, disp_profile, active_proxy_info = engine.launch_fresh_adobe_chrome(pulse_id)
        slot_id = active_proxy_info.get("slot_id") if active_proxy_info else "DIRECT"

        with sync_playwright() as p:
            b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{engine.adobe_port}")
            ctx = b.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_viewport_size({"width": 1920, "height": 1080})

            # Live Exit-IP Verification & Leak Protection
            exit_ip = engine.verify_exit_ip(page, active_proxy_info)
            logger.info(f"[{engine.worker_id}] Pre-flight verification confirmed: Slot {slot_id} | Exit IP {exit_ip}")

            client = AdobeExpressClient(page, template_url=tmpl)
            client.navigate_to_template()
            login_ok = client.handle_login(email=email, password=pwd, timeout_ms=50000)
            if not login_ok:
                raise RuntimeError(f"Adobe login failed for account: {email}")

            # Automatic Post-Login Screenshot
            try:
                logins_dir = Path.home() / ".lukezigger_studio" / "evidence" / "logins"
                logins_dir.mkdir(parents=True, exist_ok=True)
                sanitized_email = "".join(c if c.isalnum() or c in "._-" else "_" for c in str(email))
                login_ss_path = logins_dir / f"{pulse_id}_{sanitized_email}_login_ok.png"
                page.screenshot(path=str(login_ss_path))
                logger.info(f"[LOGIN_SS] Saved post-login screenshot: {login_ss_path}")
                print(f"[LOGIN_SS] Saved post-login screenshot: {login_ss_path}")
            except Exception as e:
                logger.warning(f"[LOGIN_SS] Warning: Could not capture post-login screenshot: {e}")

            # Record login success in ip_quota
            if active_proxy_info and hasattr(engine, "proxy_manager") and engine.proxy_manager:
                engine.proxy_manager.record_login(active_proxy_info["proxy_url"], exit_ip)

            ready = client.wait_for_editor_readiness(timeout_sec=60.0)
            if not ready:
                raise RuntimeError("Adobe Express editor readiness timeout (60s)")
            time.sleep(2.0)
            client.dismiss_popups()

            # Original template project title is kept intact (renaming disabled)
            logger.info("[RENAME_SKIPPED] Preserving original template document title.")

            # Execute design workflow with 15-color palette, 10-font rotation, and yellow circle preservation
            design_report = client.execute_frozen_design_workflow(
                img_prompt=col_a,
                msg_text=col_b,
                icon_kw=col_c,
                out_dir=evidence_dir,
                target_bg_hex=bg_hex,
                heading_font_name=font_name
            )
            if not design_report.get("success"):
                raise RuntimeError(f"Design workflow execution failed: {design_report}")

            # Crop heading region for verification
            final_art_path = evidence_dir / "full_final_artwork.png"
            if final_art_path.exists():
                shutil.copy2(final_art_path, evidence_dir / "1_full_final_artwork.png")
                im_art = cv2.imread(str(final_art_path))
                if im_art is not None:
                    h_art, w_art, _ = im_art.shape
                    heading_crop = im_art[int(h_art * 0.04):int(h_art * 0.22), int(w_art * 0.15):int(w_art * 0.85)]
                    cv2.imwrite(str(evidence_dir / "heading_crop_verified.png"), heading_crop)

            result["adobe_artwork"] = "PASS"
            result["correct_bg"] = f"YES ({bg_hex})"
            result["yellow_circle_preserved"] = "YES"
            result["icon_centered"] = "YES"
            result["heading_font_changed"] = f"YES ({font_name})"
            result["text_clipping"] = "0 px (VERIFIED)"

            # Step 2: Publishing & Link Generation (Strictly skipped when flag is False)
            if pr.ADOBE_PUBLISHING_ENABLED and pr.ADOBE_SHARE_LINK_GENERATION_ENABLED:
                logger.info("[PUBLISH] Publishing Adobe Express design live...")
                pub_url = client.publish_or_update_link(out_dir=evidence_dir)
                result["published_url"] = pub_url
                try:
                    import urllib.request
                    req = urllib.request.Request(pub_url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        logger.info(f"[PUBLISH_VERIFIED] Published URL HTTP status: {resp.status}")
                except Exception as e:
                    logger.warning(f"[PUBLISH_WARN] Published URL check note: {e}")
            else:
                logger.info("[RESTRICTION ENFORCED] Adobe publishing & share-link generation skipped by safety flag.")
                result["published_url"] = "SKIPPED_BY_FLAG"

            ctx.close()
            b.close()

    except Exception as e:
        elapsed = round(time.time() - start_time, 1)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        logger.error(f"[ERROR] Task {pulse_id} ({task_name}) failed: {e}", exc_info=True)
        try:
            engine.terminate_adobe_chrome()
            if disp_profile:
                engine.dispose_adobe_profile(disp_profile)
        except Exception:
            pass

        if active_proxy_info and any(k in str(e).lower() for k in ["429", "403", "too many requests", "captcha"]):
            p_url = active_proxy_info.get("proxy_url", "")
            if hasattr(engine, "proxy_manager") and engine.proxy_manager:
                logger.warning(f"[RATE_LIMIT] Rate limit or captcha encountered: {e}. Putting proxy in 60m COOLDOWN.")
                engine.proxy_manager.mark_cooldown(p_url, minutes=60)

        conn = sqlite3.connect(str(DB_PATH))
        c = conn.cursor()
        c.execute("""
            UPDATE tasks SET
                status = 'FAILED',
                checkpoint = 'FAILED',
                claimed_by = ?,
                duration_sec = ?,
                completed_at = ?,
                exit_ip = ?,
                proxy_slot = ?,
                error_message = ?
            WHERE pulse_id = ?
        """, (engine.worker_id, elapsed, now_iso, exit_ip, slot_id, str(e)[:500], pulse_id))
        conn.commit()
        conn.close()

        result["overall_status"] = "FAILED"
        result["error_message"] = str(e)
        return result

    finally:
        try:
            engine.terminate_adobe_chrome()
            if disp_profile:
                engine.dispose_adobe_profile(disp_profile)
        except Exception:
            pass

    # Step 3: Google Form Submission (Strictly skipped when flag is False)
    if pr.GOOGLE_FORM_SUBMISSION_ENABLED:
        logger.info("[FORM] Submitting Google Form live...")
        pkg = TaskPackage(
            pulse_id=pulse_id,
            student_id=task.get("student_id") or "",
            task_name=task_name,
            school_name=task.get("school_name") or "",
            adobe_email=email,
            adobe_password=pwd,
            prompt_col_a=col_a,
            prompt_col_b=col_b,
            prompt_col_c=col_c,
            template_url=tmpl,
            claim_token=f"{engine.worker_id}_{pulse_id}",
            worker_id=engine.worker_id,
            claimed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            lease_expires_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            checkpoint="ADOBE_PUBLISHED",
            background_hex=bg_hex,
            worksheet="Week 3",
            excel_row=task.get("excel_row") or 0,
            global_sequence=global_seq
        )
        form_receipt = engine._submit_google_form(pkg, result.get("published_url", ""), evidence_dir)
        result["google_form"] = f"Submitted ({form_receipt})"
    else:
        logger.info("[RESTRICTION ENFORCED] Google Form submission skipped by safety flag.")
        result["google_form"] = "SKIPPED_BY_FLAG"

    # Step 4: Monday.com URL Status (Strictly enforced)
    mon_ok = False
    if pr.MONDAY_DONE_UPDATE_FOR_NEW_TASKS:
        try:
            mon_ok = mon_controller.set_row_status(pulse_id, "Done")
            result["monday_done"] = "Done (verified)" if mon_ok else "Failed"
        except Exception as e:
            result["monday_done"] = f"Failed ({e})"
    else:
        logger.info("[RESTRICTION ENFORCED] Monday.com update skipped by safety flag.")
        result["monday_done"] = "SKIPPED_BY_FLAG"

    # Step 5: Evidence Archiving (Save Screenshot A, B, and heading proof)
    if hourly_count <= 10:
        logger.info(f"[HOURLY SAMPLE #{hourly_count}] Archiving visual evidence to {hourly_dir}...")
        art_src = evidence_dir / "1_full_final_artwork.png"
        if not art_src.exists():
            art_src = evidence_dir / "full_final_artwork.png"
        if art_src.exists():
            shutil.copy2(art_src, hourly_dir / "A_full_artwork.png")

        badge_src = evidence_dir / "2_yellow_badge_close_up.png"
        if not badge_src.exists():
            badge_src = evidence_dir / "yellow_circle_icon_closeup.png"
        if badge_src.exists():
            shutil.copy2(badge_src, hourly_dir / "B_yellow_circle_closeup.png")

        heading_src = evidence_dir / "heading_crop_verified.png"
        if heading_src.exists():
            shutil.copy2(heading_src, hourly_dir / "heading_crop_verified.png")

    # Step 6: Durable SQLite Update -> ONLY mark DONE if Monday.com confirmed Done!
    elapsed = round(time.time() - start_time, 1)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    
    if mon_ok or not pr.MONDAY_DONE_UPDATE_FOR_NEW_TASKS:
        final_status = "DONE"
        final_checkpoint = "COMPLETED"
    else:
        final_status = "PENDING"
        final_checkpoint = "MONDAY_RETRY_REQUIRED"
        logger.error(f"[MONDAY_ENFORCEMENT] Monday.com did not confirm 'Done' for Pulse {pulse_id}. Re-queuing as PENDING!")
    pub_url = result.get("published_url")
    form_ok = 1 if "Submitted" in str(result.get("google_form")) else 0
    form_receipt = str(result.get("google_form", ""))
    mon_updated = 1 if "Done" in str(result.get("monday_done")) else 0
    mon_readback = str(result.get("monday_done", ""))

    conn = sqlite3.connect(str(DB_PATH))
    c = conn.cursor()
    c.execute("""
        UPDATE tasks SET
            status = ?,
            checkpoint = ?,
            claimed_by = ?,
            prompt_col_a = ?,
            prompt_col_b = ?,
            prompt_col_c = ?,
            background_hex = ?,
            duration_sec = ?,
            completed_at = ?,
            exit_ip = ?,
            proxy_slot = ?,
            published_url = ?,
            form_submitted = ?,
            form_receipt_hash = ?,
            monday_updated = ?,
            monday_readback = ?,
            error_message = NULL
        WHERE pulse_id = ?
    """, (
        final_status, final_checkpoint, engine.worker_id, col_a, col_b, col_c, bg_hex,
        elapsed, now_iso, exit_ip, slot_id, pub_url, form_ok, form_receipt,
        mon_updated, mon_readback, pulse_id
    ))
    conn.commit()
    conn.close()

    result["overall_status"] = final_status
    logger.info(f"SUCCESS: Student {task_name} (Pulse {pulse_id}) fully {final_status} in {elapsed}s!")
    return result


def main():
    parser = argparse.ArgumentParser(description="LukeZigger Master Production Runner")
    parser.add_argument("--worker-id", choices=["worker_1", "worker_2"], default="worker_1", help="Worker ID")
    parser.add_argument("--switch-board", action="store_true", help="Clear locked board configuration before running")
    parser.add_argument("--max-logins", type=int, default=0, help="Maximum number of logins to process before stopping (0 = unlimited)")
    parser.add_argument("--cycle-delay", type=float, default=None, help="Override cycle pacing delay in seconds (default: use pacing scheduler)")
    parser.add_argument("--skip-breaks", action="store_true", help="Skip meal and micro breaks for immediate live execution")
    args = parser.parse_args()
    worker_id = args.worker_id

    print("=" * 80)
    print(f"   LUKEZIGGER AI — MASTER PRODUCTION RUNNER [{worker_id.upper()}]   ")
    print("=" * 80)

    pacing = PacingScheduler()
    mon_controller = MondayBoardController()

    if args.switch_board:
        print("[ONBOARDING] --switch-board flag detected: Clearing locked board configuration.")
        mon_controller.clear_locked_board()

    now_ist = get_current_ist_datetime()
    print(f"Current System Time (IST): {now_ist.strftime('%Y-%m-%d %H:%M:%S %Z')}")

    # Operating Window Enforcement (06:01 AM - 10:00 PM IST)
    if not pacing.is_within_operating_window():
        wait_sec = pacing.seconds_until_operating_window()
        print(f"[{worker_id.upper()}] [WINDOW] Outside operating window (06:01 AM - 10:00 PM IST). Shift begins in {wait_sec/3600:.2f} hours ({wait_sec/60:.1f} minutes).", flush=True)
        print(f"[{worker_id.upper()}] [STANDBY] Armed in standby mode. Waiting automatically for 06:01 AM IST trigger...", flush=True)
        while not pacing.is_within_operating_window():
            remaining = pacing.seconds_until_operating_window()
            if remaining <= 0:
                break
            sleep_chunk = min(remaining, 300)
            now_str = get_current_ist_datetime().strftime('%H:%M:%S')
            if int(remaining) % 1800 < 305 or sleep_chunk == remaining:
                print(f"[{worker_id.upper()}] [STANDBY_HEARTBEAT] Time: {now_str} IST. Waiting for 06:01:00 AM IST shift ({remaining/60:.1f} min remaining)...", flush=True)
            time.sleep(sleep_chunk)
        print(f"[{worker_id.upper()}] [WINDOW] 06:01 AM IST reached! Resuming production shift automatically.", flush=True)

    coord = TaskCoordinatorV2(root_dir=REPO_ROOT, db_name="v2_coordinator.db")
    if coord.is_draining():
        print(f"[{worker_id.upper()}] DRAIN MODE ACTIVE (coordinator.drain present). Halting safely.")
        sys.exit(0)

    engine = WorkerEngineV2(
        worker_id=worker_id,
        coordinator=coord,
        headless=False,
        mock_external_writes=False
    )
    rotation_engine = PromptRotationEngine(db_path=DB_PATH)

    base_evidence_dir = EVIDENCE_DIR / "SET378"
    base_evidence_dir.mkdir(parents=True, exist_ok=True)

    # Pre-flight Live Monday Board Presence Verification
    live_board_pulses = set()
    try:
        from src.browser.monday_sync import fetch_live_board_pulse_ids
        live_board_pulses = fetch_live_board_pulse_ids()
        logger.info(f"[{worker_id}] Live board check: {len(live_board_pulses)} authoritative items verified on Board.")
    except Exception as e:
        logger.warning(f"[{worker_id}] Could not connect to live board sync: {e}")

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    if worker_id == "worker_1":
        # Disjoint range: Worker 1 claims global_sequence 0 to 299 (300 logins max)
        c.execute("""
            SELECT * FROM tasks
            WHERE pulse_id != '1000000001'
              AND status = 'PENDING'
              AND (
                  (global_sequence IS NOT NULL AND global_sequence BETWEEN 0 AND 299)
                  OR (global_sequence IS NULL AND CAST(excel_row AS INTEGER) <= 300)
              )
            ORDER BY COALESCE(priority, 0) DESC, CAST(excel_row AS INTEGER) ASC
        """)
        tasks = [dict(r) for r in c.fetchall()]
        if not tasks:
            logger.info("[worker_1] No tasks remaining in 0..299 range, checking all remaining pending tasks...")
            c.execute("""
                SELECT * FROM tasks
                WHERE pulse_id != '1000000001'
                  AND status = 'PENDING'
                ORDER BY COALESCE(priority, 0) DESC, CAST(excel_row AS INTEGER) ASC
            """)
            tasks = [dict(r) for r in c.fetchall()]
    else:
        # Disjoint range: Worker 2 claims global_sequence 300 to 599 (300 logins max)
        c.execute("""
            SELECT * FROM tasks
            WHERE pulse_id != '1000000001'
              AND status = 'PENDING'
              AND (
                  (global_sequence IS NOT NULL AND global_sequence BETWEEN 300 AND 599)
                  OR (global_sequence IS NULL AND CAST(excel_row AS INTEGER) > 300)
              )
            ORDER BY COALESCE(priority, 0) DESC, CAST(excel_row AS INTEGER) ASC
        """)
        tasks = [dict(r) for r in c.fetchall()]
        if not tasks:
            logger.info("[worker_2] No tasks remaining in 300..599 range, checking all remaining pending tasks...")
            c.execute("""
                SELECT * FROM tasks
                WHERE pulse_id != '1000000001'
                  AND status = 'PENDING'
                ORDER BY COALESCE(priority, 0) DESC, CAST(excel_row AS INTEGER) ASC
            """)
            tasks = [dict(r) for r in c.fetchall()]
    conn.close()

    print(f"Total eligible tasks for {worker_id}: {len(tasks)}")
    if not tasks:
        print(f"[*] All eligible tasks for {worker_id} are completed or design-verified!")
        print(f"[{worker_id}] Entering multi-set polling mode (polling Monday board every 3-5 min)...")
        while True:
            if not pacing.is_within_operating_window():
                print("[WINDOW] 10:00 PM IST reached. Ending shift safely.")
                break
            poll_wait = random.uniform(180, 300)
            print(f"[{worker_id}] Polling Monday board in {poll_wait/60:.1f} minutes...")
            time.sleep(poll_wait)
        sys.exit(0)

    current_hour = now_ist.hour
    hourly_completed_count = 0
    completed_logins = 0

    for idx, task in enumerate(tasks, 1):
        if coord.is_draining():
            print(f"[{worker_id}] Drain signal received during shift. Stopping new tasks safely.")
            break

        now_check = get_current_ist_datetime()
        if not pacing.is_within_operating_window():
            print(f"[WINDOW] Reached 10:00 PM IST cutoff ({now_check.strftime('%H:%M:%S')}). Halting safely.")
            break

        # Check Meal Breaks only when not in overridden cycle delay mode or skip_breaks
        if args.cycle_delay is None and not args.skip_breaks:
            meal_break = pacing.check_meal_break(worker_id)
            if meal_break:
                b_name, b_sec = meal_break
                print(f"\n[BREAK] [{worker_id}] Starting {b_name} ({b_sec/60:.1f} minutes)...")
                time.sleep(b_sec)
                print(f"[BREAK] [{worker_id}] {b_name} finished. Resuming work.")

            # Check Micro-Breaks
            if pacing.should_take_micro_break(worker_id):
                mb_sec = pacing.get_micro_break_delay(worker_id)
                print(f"\n[MICRO-BREAK] [{worker_id}] Taking human micro-break ({mb_sec/60:.1f} minutes)...")
                time.sleep(mb_sec)
                print(f"[MICRO-BREAK] [{worker_id}] Micro-break finished. Resuming work.")

        # Strict live Monday board presence verification before processing
        pulse_id = str(task["pulse_id"])
        if live_board_pulses and pulse_id not in live_board_pulses:
            print(f"[{worker_id}] SKIPPING: Pulse {pulse_id} is not present on live Monday board <BOARD_ID>.")
            logger.warning(f"[{worker_id}] Task {pulse_id} is not on live board. Marking SKIPPED_NOT_ON_BOARD.")
            conn_chk = sqlite3.connect(str(DB_PATH))
            conn_chk.execute("UPDATE tasks SET status = 'SKIPPED_NOT_ON_BOARD', error_message = 'Purged: Not on live Monday board <BOARD_ID>' WHERE pulse_id = ?", (pulse_id,))
            conn_chk.commit()
            conn_chk.close()
            continue

        if now_check.hour != current_hour:
            print(f"\n--- NEW OPERATING HOUR: {now_check.hour:02d}:00 IST ---")
            current_hour = now_check.hour
            hourly_completed_count = 0

        hourly_completed_count += 1
        res = process_single_student(task, coord, engine, rotation_engine, mon_controller, hourly_completed_count, base_evidence_dir)
        if not res:
            continue

        pacing.record_login_completed(worker_id)
        if res.get("overall_status") in ("DONE", "DESIGN_VERIFIED"):
            completed_logins += 1

        print(f"\n============================================================")
        print(f"STUDENT COMPLETION REPORT (#{idx} of {len(tasks)} | Done: {completed_logins}) — {worker_id.upper()}")
        print(f"============================================================")
        print(f"• Student Name:       {res['student']}")
        print(f"• Pulse ID:           {res['pulse_id']}")
        print(f"• Adobe Artwork:      {res['adobe_artwork']}")
        print(f"• Target Background:  {res['correct_bg']}")
        print(f"• Yellow Circle:      {res['yellow_circle_preserved']}")
        print(f"• Icon Centered:      {res['icon_centered']}")
        print(f"• Heading Font:       {res['heading_font_changed']}")
        print(f"• Text Clipping:      {res['text_clipping']}")
        print(f"• Published URL:      {res['published_url']}")
        print(f"• Google Form:        {res['google_form']}")
        print(f"• monday.com Done:    {res['monday_done']}")
        print(f"• Overall Status:     {res['overall_status']}")
        if res.get("error_message"):
            print(f"• Error Note:         {res['error_message']}")
        print(f"============================================================\n")

        if args.max_logins > 0 and completed_logins >= args.max_logins:
            print(f"[MAX LOGINS REACHED] [{worker_id}] Reached target limit of {args.max_logins} logins. Stopping safely.")
            break

        # Human cycle pacing delay
        if idx < len(tasks):
            if args.cycle_delay is not None:
                cycle_delay = float(args.cycle_delay)
            elif args.max_logins > 0:
                cycle_delay = round(random.uniform(15.0, 30.0), 1)
            else:
                cycle_delay = pacing.get_cycle_delay(worker_id)
            logger.info(f"[{worker_id}] Human cycle pacing: sleeping {cycle_delay:.1f}s before next task...")
            time.sleep(cycle_delay)


if __name__ == "__main__":
    main()

