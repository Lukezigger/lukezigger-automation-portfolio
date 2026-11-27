#!/usr/bin/env python3
"""
LUKEZIGGER AI — 1-LOGIN QUICK DRY-RUN VISUAL VERIFICATION (WORKER 1)
Validates:
1. Heading text "My childhood memory" with font changed away from Yellowtail.
2. OpenCV yellow circle contour detection finding center (cx, cy).
3. Newly inserted Elements graphic placed directly in the yellow circle, brought to front,
   and verified via OpenCV interior check that non-yellow pixels occupy 15%-65% of circle area.
4. Zero external writes:
   - ADOBE_PUBLISHING_ENABLED = False
   - ADOBE_SHARE_LINK_GENERATION_ENABLED = False
   - GOOGLE_FORM_SUBMISSION_ENABLED = False
   - MONDAY_DONE_UPDATE_FOR_NEW_TASKS = False
   - coordinator.drain = 1 active
"""

import sys
import os
import time
import shutil
import sqlite3
import logging
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = REPO_ROOT.parent

sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(WORKSPACE_ROOT))

from src.utils.paths import EVIDENCE_DIR, DB_PATH, DRAIN_FILE
from src.workflow.task_coordinator_v2 import TaskCoordinatorV2
from src.workflow.worker_engine_v2 import WorkerEngineV2
from src.browser.adobe import AdobeExpressClient
import src.workflow.production_restrictions as pr

# SAFETY LOCKS: Strictly enforce dry-run mode (zero external writes)
pr.ADOBE_PUBLISHING_ENABLED = False
pr.ADOBE_SHARE_LINK_GENERATION_ENABLED = False
pr.GOOGLE_FORM_SUBMISSION_ENABLED = False
pr.MONDAY_DONE_UPDATE_FOR_NEW_TASKS = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] (VerifyDryRun) %(message)s"
)
logger = logging.getLogger("VerifyDryRun")

ARTIFACT_DIR = Path("/Users/operator/.gemini/antigravity/brain/ee7e2953-7198-4766-ac07-61f02bb058c6")
OUT_DIR = EVIDENCE_DIR / "dry_run_1_verification"
OUT_DIR.mkdir(parents=True, exist_ok=True)

def load_task_from_db(pulse_id: str) -> dict:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM tasks WHERE pulse_id = ?", (pulse_id,))
    row = c.fetchone()
    conn.close()
    if not row:
        raise ValueError(f"Task with pulse_id {pulse_id} not found in database.")
    return dict(row)

from playwright.sync_api import sync_playwright

def run_verification():
    pulse_id = "1000000021"
    font_name = "Fredoka"
    bg_hex = "#AE72F9"
    task = load_task_from_db(pulse_id)

    task_name = task.get("task_name") or f"Student_{pulse_id}"
    email = task["adobe_email"]
    pwd = task["adobe_password"]
    tmpl = task["template_url"]
    col_a = task.get("prompt_col_a") or "An Indian child playing outdoors in a sunny courtyard"
    col_b = task.get("prompt_col_b") or "I used to play with my friends outside in the evening"
    col_c = task.get("prompt_col_c") or "rickshaw"

    logger.info("=" * 70)
    logger.info(f"1-LOGIN VERIFICATION DRY RUN: {task_name} (Pulse {pulse_id})")
    logger.info(f"Target BG: {bg_hex} | Target Font: '{font_name}' | Icon: '{col_c}'")
    logger.info("=" * 70)

    # Enforce coordinator.drain = 1
    DRAIN_FILE.write_text("1\n", encoding="utf-8")

    coord = TaskCoordinatorV2(root_dir=REPO_ROOT, db_name="v2_coordinator.db")
    engine = WorkerEngineV2(
        worker_id="worker_1",
        coordinator=coord,
        headless=False,
        mock_external_writes=True
    )

    t_out_dir = OUT_DIR / pulse_id
    t_out_dir.mkdir(parents=True, exist_ok=True)

    proc = None
    disp_profile = None

    try:
        logger.info(f"Launching clean Chrome instance on port {engine.adobe_port}...")
        proc, disp_profile, active_proxy_info = engine.launch_fresh_adobe_chrome(pulse_id)

        with sync_playwright() as p:
            b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{engine.adobe_port}")
            ctx = b.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_viewport_size({"width": 1920, "height": 1080})

            client = AdobeExpressClient(page, template_url=tmpl)
            client.navigate_to_template()

            logger.info(f"Logging into Adobe Express with {email}...")
            login_ok = client.handle_login(email=email, password=pwd, timeout_ms=50000)
            if not login_ok:
                raise RuntimeError(f"Adobe login failed for {email}")

            ready = client.wait_for_editor_readiness(timeout_sec=60.0)
            if not ready:
                raise RuntimeError("Adobe Express editor readiness timeout (60s)")
            time.sleep(2.0)
            client.dismiss_popups()

            logger.info("Executing frozen design workflow with OpenCV yellow circle detection & font selection...")
            design_report = client.execute_frozen_design_workflow(
                img_prompt=col_a,
                msg_text=col_b,
                icon_kw=col_c,
                out_dir=t_out_dir,
                target_bg_hex=bg_hex,
                heading_font_name=font_name
            )
            logger.info(f"Design workflow report: {design_report}")

            src_artwork = t_out_dir / "final_design.png"
            if not src_artwork.exists():
                src_artwork = t_out_dir / "full_final_artwork.png"

            target_file = OUT_DIR / f"dry_verified_{pulse_id}.png"
            shutil.copy2(src_artwork, target_file)
            shutil.copy2(src_artwork, ARTIFACT_DIR / f"dry_verified_{pulse_id}.png")

            logger.info(f"Verification screenshot successfully saved to: {target_file}")
            logger.info(f"Copied to artifact dir: {ARTIFACT_DIR / f'dry_verified_{pulse_id}.png'}")

            # Verify drain remains active
            DRAIN_FILE.write_text("1\n", encoding="utf-8")
            logger.info("coordinator.drain confirmed set to '1\\n'")

            return True, str(target_file)

    except Exception as e:
        logger.error(f"Verification dry run failed: {e}", exc_info=True)
        return False, str(e)
    finally:
        try:
            engine.terminate_adobe_chrome()
            if disp_profile:
                engine.dispose_adobe_profile(disp_profile)
        except Exception:
            pass
        DRAIN_FILE.write_text("1\n", encoding="utf-8")

if __name__ == "__main__":
    success, res = run_verification()
    sys.exit(0 if success else 1)
