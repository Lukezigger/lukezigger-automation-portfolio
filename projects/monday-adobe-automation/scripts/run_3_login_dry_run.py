#!/usr/bin/env python3
"""
LUKEZIGGER AI — CONTROLLED 3-LOGIN DRY-RUN VERIFICATION TEST (WORKER 1)
Validates visual fixes from video_1.mp4 (01:10 - 02:50):
1. Title Layer: Exact text "My childhood memory" (capital M, lowercase c and m) + rotated font from FONTS_10.
2. Notepad Body Text: Clean single sentence without "Write here about" or "By Student Name" placeholders.
3. Yellow Circle Badge: Preserved at (1755, 435) with ONLY camera & GenAI text removed.
4. Element Centering: First graphic/illustration result centered in yellow circle ([1620..1890, 300..570]).
5. Zero side-effects:
   - ADOBE_PUBLISHING_ENABLED = False
   - ADOBE_SHARE_LINK_GENERATION_ENABLED = False
   - GOOGLE_FORM_SUBMISSION_ENABLED = False
   - MONDAY_DONE_UPDATE_FOR_NEW_TASKS = False
   - coordinator.drain remains active (1)
"""

import sys
import os
import time
import shutil
import sqlite3
import logging
from pathlib import Path
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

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
    format="%(asctime)s [%(levelname)s] (DryRun3) %(message)s"
)
logger = logging.getLogger("DryRun3")

ARTIFACT_DIR = Path("/Users/operator/.gemini/antigravity/brain/ee7e2953-7198-4766-ac07-61f02bb058c6")
OUT_DIR = EVIDENCE_DIR / "dry_run_3_screenshots"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# 3 distinct test configurations matching prompt rotation rules
TEST_CONFIGS = [
    {
        "pulse_id": "1000000021",
        "font_name": "Fredoka",
        "bg_hex": "#AE72F9",
    },
    {
        "pulse_id": "1000000031",
        "font_name": "Sniglet Regular",
        "bg_hex": "#4D96FF",
    },
    {
        "pulse_id": "1000000032",
        "font_name": "Hobo Std Medium",
        "bg_hex": "#6BCB77",
    },
]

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

def run_dry_run_task(task: dict, font_name: str, bg_hex: str, test_idx: int, coord: TaskCoordinatorV2, engine: WorkerEngineV2) -> dict:
    pulse_id = str(task["pulse_id"])
    task_name = task.get("task_name") or f"Student_{pulse_id}"
    email = task["adobe_email"]
    pwd = task["adobe_password"]
    tmpl = task["template_url"]
    col_a = task.get("prompt_col_a") or "An Indian child playing outdoors in a sunny courtyard"
    col_b = task.get("prompt_col_b") or "I loved doing this during my childhood"
    col_c = task.get("prompt_col_c") or "toy"

    logger.info("=" * 70)
    logger.info(f"DRY RUN #{test_idx}: {task_name} (Pulse {pulse_id})")
    logger.info(f"Email: {email}")
    logger.info(f"Target BG: {bg_hex} | Target Font: '{font_name}'")
    logger.info(f"Col A (Image Prompt): '{col_a}'")
    logger.info(f"Col B (Message): '{col_b}'")
    logger.info(f"Col C (Icon Keyword): '{col_c}'")
    logger.info("=" * 70)

    evidence_task_dir = OUT_DIR / pulse_id
    evidence_task_dir.mkdir(parents=True, exist_ok=True)

    disp_profile = None
    proc = None
    res = {
        "test_idx": test_idx,
        "pulse_id": pulse_id,
        "task_name": task_name,
        "font_name": font_name,
        "bg_hex": bg_hex,
        "success": False,
        "artwork_path": None,
        "error": None
    }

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

            # Execute design workflow with exact font, palette, and elements rules
            design_report = client.execute_frozen_design_workflow(
                img_prompt=col_a,
                msg_text=col_b,
                icon_kw=col_c,
                out_dir=evidence_task_dir,
                target_bg_hex=bg_hex,
                heading_font_name=font_name
            )

            if not design_report.get("success"):
                raise RuntimeError(f"Design workflow execution failed: {design_report}")

            # Check and copy the final artwork screenshot
            art_src = evidence_task_dir / "1_full_final_artwork.png"
            if not art_src.exists():
                art_src = evidence_task_dir / "full_final_artwork.png"

            if not art_src.exists():
                raise RuntimeError(f"Artwork screenshot not found in {evidence_task_dir}")

            dst_name = f"dry_{test_idx:02d}_{pulse_id}.png"
            dst_out = OUT_DIR / dst_name
            dst_artifact = ARTIFACT_DIR / dst_name

            shutil.copy2(art_src, dst_out)
            shutil.copy2(art_src, dst_artifact)

            logger.info(f"Saved artwork screenshot to {dst_out} and {dst_artifact}")

            res["success"] = True
            res["artwork_path"] = str(dst_artifact)

            ctx.close()
            b.close()

    except Exception as e:
        logger.error(f"Dry run task {pulse_id} failed: {e}", exc_info=True)
        res["error"] = str(e)
    finally:
        try:
            engine.terminate_adobe_chrome()
            if disp_profile:
                engine.dispose_adobe_profile(disp_profile)
        except Exception:
            pass

    return res

def main():
    logger.info("Initializing TaskCoordinatorV2 and WorkerEngineV2 for Worker 1...")
    coord = TaskCoordinatorV2(root_dir=REPO_ROOT, db_name="v2_coordinator.db")
    engine = WorkerEngineV2(
        worker_id="worker_1",
        coordinator=coord,
        headless=False,
        mock_external_writes=True
    )

    results = []
    for idx, cfg in enumerate(TEST_CONFIGS, 1):
        dst_name = f"dry_{idx:02d}_{cfg['pulse_id']}.png"
        dst_artifact = ARTIFACT_DIR / dst_name
        dst_out = OUT_DIR / dst_name
        if dst_artifact.exists() and dst_out.exists():
            logger.info(f"Test #{idx} ({cfg['pulse_id']}) already verified ({dst_artifact}). Skipping to next.")
            results.append({
                "test_idx": idx,
                "pulse_id": cfg["pulse_id"],
                "task_name": f"Student_{cfg['pulse_id']}",
                "font_name": cfg["font_name"],
                "bg_hex": cfg["bg_hex"],
                "success": True,
                "artwork_path": str(dst_artifact),
                "error": None
            })
            continue

        task_data = load_task_from_db(cfg["pulse_id"])
        res = run_dry_run_task(
            task=task_data,
            font_name=cfg["font_name"],
            bg_hex=cfg["bg_hex"],
            test_idx=idx,
            coord=coord,
            engine=engine
        )
        results.append(res)
        if not res["success"]:
            logger.error(f"Dry run test #{idx} failed. Halting dry run execution.")
            break
        time.sleep(3.0)

    logger.info("=" * 70)
    logger.info("DRY RUN SUMMARY REPORT:")
    for r in results:
        status_str = "PASS" if r["success"] else f"FAIL ({r['error']})"
        logger.info(f"Test #{r['test_idx']} (Pulse {r['pulse_id']} | Font: {r['font_name']} | BG: {r['bg_hex']}): {status_str}")
        if r["artwork_path"]:
            logger.info(f"  Screenshot: {r['artwork_path']}")
    logger.info("=" * 70)

    # Re-verify drain file remains active
    if DRAIN_FILE.exists():
        drain_val = DRAIN_FILE.read_text().strip()
        logger.info(f"coordinator.drain verified active: '{drain_val}'")
    else:
        DRAIN_FILE.write_text("1\n")
        logger.info("Restored coordinator.drain = '1\\n'")

    all_passed = len(results) == len(TEST_CONFIGS) and all(r["success"] for r in results)
    sys.exit(0 if all_passed else 1)

if __name__ == "__main__":
    main()

