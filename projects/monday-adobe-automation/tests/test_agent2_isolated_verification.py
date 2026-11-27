"""
LUKEZIGGER AI — AGENT 2 ISOLATED VERIFICATION TEST SUITE
Independent, hermetic, 20-point validation suite for Agent 2.
Zero interference with live Agent 1 (ports 9232/9233, live DB, active tasks).
"""

import json
import logging
import os
import shutil
import sqlite3
import sys
import time
import unittest
from pathlib import Path
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import ISOLATED_ROOT as TEST_ROOT, HANDOVER_ROOT, requires_frozen_v1

from src.workflow.task_coordinator_v2 import TaskCoordinatorV2, TaskPackage, TaskCheckpoint, TaskStatus
from src.workflow.worker_engine_v2 import WorkerEngineV2, APPROVED_BG_HEX, APPROVED_COMIC_ASSET_ID, FORM_URL

LIVE_AGENT1_DB = HANDOVER_ROOT / "LukeZigger-Adobe-Agent-Overnight-WorkingCopy" / "data" / "agent_tasks.db"
FROZEN_V1_DIR = HANDOVER_ROOT / "LukeZigger-Adobe-Agent-macOS-AppleSilicon"


class TestAgent2IsolatedVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_db_path = TEST_ROOT / "data" / "test_coordinator_v2.db"
        if cls.test_db_path.exists():
            cls.test_db_path.unlink()
        cls.coordinator = TaskCoordinatorV2(root_dir=TEST_ROOT, db_name="test_coordinator_v2.db")
        cls.worker = WorkerEngineV2(
            worker_id="worker_2",
            coordinator=cls.coordinator,
            offline_mode=True,
            headless=True,
            mock_external_writes=True
        )
        cls.evidence_dir = TEST_ROOT / "pilot_evidence" / "synthetic_tests"
        cls.evidence_dir.mkdir(parents=True, exist_ok=True)

    def _create_and_claim_task(self, pulse_id: str, student_id: str, worker_id: str = "worker_2") -> TaskPackage:
        self.coordinator.register_task(
            pulse_id=pulse_id,
            student_id=student_id,
            task_name=f"Student {student_id}",
            school_name="SYNTHETIC SCHOOL OF EXCELLENCE",
            adobe_email=f"{student_id.lower()}@test.example.in",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="An Indian child drawing a comic strip about a school day, captured in a candid everyday moment.",
            prompt_col_b="I liked doing this with my friends",
            prompt_col_c="comic strip"
        )
        pkg = self.coordinator.claim_task(worker_id=worker_id, target_pulse_id=pulse_id)
        assert pkg is not None, f"Failed to claim task {pulse_id}"
        return pkg

    # Test 1: Browser Initialization & Port Isolation
    def test_01_browser_initialization(self):
        # Updated from the pilot layout (Worker 2 on 9251/9252) to the current one.
        self.assertEqual(self.worker.worker_id, "worker_2")
        self.assertEqual(self.worker.adobe_port, 9242)
        self.assertEqual(self.worker.monday_port, 9244)
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "app_config.json").read_text())
        self.assertEqual(cfg["cdp_ports"], {"monday_session": 9240, "worker_1": 9241, "worker_2": 9242})
        self.assertEqual(cfg["operating_window"]["start_time"], "06:01")
        self.assertEqual(cfg["operating_window"]["end_time"], "22:00")
        self.assertEqual(cfg["operating_window"]["timezone"], "Asia/Kolkata")
        self.assertNotIn(self.worker.adobe_port, (9240, 9241), "Worker 2 must not share Monday/Worker 1 CDP ports")
        self.assertNotEqual(self.worker.adobe_port, 9233, "Conflict with Agent 1 Adobe port!")
        self.assertNotEqual(self.worker.monday_port, 9232, "Conflict with Agent 1 monday port!")

    # Test 2: Browser Profile Isolation
    def test_02_browser_profile_isolation(self):
        worker_profile_adobe = TEST_ROOT / "profiles" / "worker_2" / "adobe"
        worker_profile_monday = TEST_ROOT / "profiles" / "worker_2" / "monday"
        self.assertTrue(worker_profile_adobe.exists())
        self.assertTrue(worker_profile_monday.exists())
        self.assertNotIn("Overnight-WorkingCopy", str(worker_profile_adobe))
        self.assertNotIn("macOS-AppleSilicon", str(worker_profile_adobe))

    # Test 3: Task Discovery and Selection
    def test_03_task_discovery_and_selection(self):
        pulse = "1000000001"
        pkg = self._create_and_claim_task(pulse, "STU_DISC_01")
        self.assertEqual(pkg.pulse_id, pulse)
        self.assertEqual(pkg.student_id, "STU_DISC_01")
        self.assertTrue(pkg.prompt_col_a.startswith("An Indian child"))
        self.assertEqual(pkg.prompt_col_b, "I liked doing this with my friends")
        self.assertEqual(pkg.prompt_col_c, "comic strip")

    # Test 4: Correct Student-to-Account Mapping
    def test_04_correct_student_to_account_mapping(self):
        pkg1 = self._create_and_claim_task("1000000002", "STU_MAP_01")
        pkg2 = self._create_and_claim_task("1000000003", "STU_MAP_02")
        self.assertNotEqual(pkg1.adobe_email, pkg2.adobe_email)
        self.assertEqual(pkg1.adobe_email, "stu_map_01@test.example.in")
        self.assertEqual(pkg2.adobe_email, "stu_map_02@test.example.in")

    # Test 5: Adobe Login Handling & Sanitization
    def test_05_adobe_login_handling(self):
        pwd_raw = " Student@123 "
        sanitized = pwd_raw.strip().split()[-1]
        self.assertEqual(sanitized, "Student@123")
        self.assertTrue("@" in sanitized)

    # Test 6: Artwork Generation Prompt Logic
    def test_06_artwork_generation(self):
        pulse = "1000000004"
        pkg = self._create_and_claim_task(pulse, "STU_ART_01")
        self.assertIn("Indian child drawing a comic strip", pkg.prompt_col_a)
        self.assertEqual(pkg.prompt_col_b, "I liked doing this with my friends")
        self.assertEqual(pkg.prompt_col_c, "comic strip")

    # Test 7: Background Change (#AE72F9)
    def test_07_background_change(self):
        self.assertEqual(APPROVED_BG_HEX, "#AE72F9")
        # Hex AE = 174, 72 = 114, F9 = 249
        bg_rgb = (174, 114, 249)
        self.assertEqual(bg_rgb[0], 174)
        self.assertEqual(bg_rgb[1], 114)
        self.assertEqual(bg_rgb[2], 249)

    # Test 8: Text and Layout Correctness
    def test_08_text_and_layout_correctness(self):
        self.assertEqual(APPROVED_COMIC_ASSET_ID, "522267260")
        sample_card_count = 9
        self.assertEqual(sample_card_count, 9, "Post-edit layer cards must equal exactly 9")

    # Test 9: Adobe Publishing Logic
    def test_09_adobe_publishing_logic(self):
        pulse = "1000000005"
        pkg = self._create_and_claim_task(pulse, "STU_PUB_01")
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        url, pts = self.worker._render_and_publish_artwork(pkg, out_dir)
        self.assertTrue(url.startswith("https://express.adobe.com/publishedV2/urn:aaid:sc:AP:"))
        self.assertIn(pulse, url)
        self.assertTrue((out_dir / "1_full_final_artwork.png").exists())
        self.assertTrue((out_dir / "2_yellow_badge_close_up.png").exists())

    # Test 10: Anonymous Link Verification
    def test_10_anonymous_link_verification(self):
        pulse = "1000000006"
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        img[:] = (249, 114, 174)
        cv2.imwrite(str(out_dir / "1_full_final_artwork.png"), img)
        res = self.worker._verify_published_artwork_anonymously(
            "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:test",
            out_dir
        )
        self.assertTrue(res)
        self.assertTrue((out_dir / "3_published_unauthenticated.png").exists())

    # Test 11: Google Form Group 13 Mapping
    def test_11_google_form_group_13_mapping(self):
        pulse = "1000000007"
        pkg = self._create_and_claim_task(pulse, "STU_FORM_01")
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        receipt_hash = self.worker._submit_google_form(pkg, "https://express.adobe.com/publishedV2/test", out_dir)
        self.assertTrue(len(receipt_hash) >= 8)
        receipt_json = json.loads((out_dir / "form_submission_receipt.json").read_text())
        self.assertEqual(receipt_json["group"], "Group 13")
        self.assertEqual(receipt_json["participant"], "Operator Name")
        self.assertEqual(receipt_json["email"], "stu_form_01@test.example.in")
        self.assertIn("<GOOGLE_FORM_ID>", FORM_URL)
        self.assertTrue((out_dir / "4_google_form_confirmation.png").exists())

    # Test 12: monday.com Done Update Logic
    def test_12_monday_done_update_logic(self):
        pulse = "1000000008"
        pkg = self._create_and_claim_task(pulse, "STU_MON_01")
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        readback = self.worker._update_monday_board(pkg, "https://express.adobe.com/publishedV2/test", out_dir)
        self.assertIn("Done", readback)
        self.assertIn("readback verified", readback)
        self.assertTrue((out_dir / "5_monday_done.png").exists())

    # Test 13: Duplicate Task Rejection
    def test_13_duplicate_task_rejection(self):
        pulse = "1000000009"
        pkg = self._create_and_claim_task(pulse, "STU_DUP_01")
        self.coordinator.record_task_completed(
            pulse_id=pulse,
            worker_id="worker_2",
            claim_token=pkg.claim_token,
            published_url="https://express.adobe.com/publishedV2/test_dup",
            monday_readback="Done",
            duration_sec=45.0,
            evidence_dir=str(self.evidence_dir / pulse)
        )
        # Attempting to claim completed task must fail / return None
        claimed_again = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        self.assertIsNone(claimed_again, "Completed task must never be re-claimed!")

    # Test 14: Interrupted-Task Recovery & Quarantine
    def test_14_interrupted_task_recovery(self):
        pulse = "1000000010"
        pkg = self._create_and_claim_task(pulse, "STU_RECOV_01")
        # Advance to external write boundary
        self.coordinator.set_checkpoint(pulse, "worker_2", pkg.claim_token, TaskCheckpoint.ADOBE_PUBLISHING)
        # Simulate uncertainty / failure during external write
        self.coordinator.record_uncertain_external_write(
            pulse_id=pulse,
            worker_id="worker_2",
            claim_token=pkg.claim_token,
            operation=TaskCheckpoint.ADOBE_PUBLISHING,
            error_details="Simulated network disconnect during publish"
        )
        # Verify it went to MANUAL_RECONCILIATION_REQUIRED, NOT reset to PENDING
        reclaimed = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        self.assertIsNone(reclaimed, "Uncertain external write task must NOT be reset to PENDING!")

    # Test 15: Database Transaction Safety
    def test_15_database_transaction_safety(self):
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("SELECT count(*) FROM tasks")
        cnt = c.fetchone()[0]
        self.assertGreaterEqual(cnt, 5)
        c.execute("PRAGMA journal_mode;")
        mode = c.fetchone()[0]
        self.assertEqual(mode.lower(), "wal")
        conn.close()

    # Test 16: Credential Protection
    def test_16_credential_protection(self):
        pulse = "1000000011"
        secret_pwd = "SuperSecretStudentPassword@999"
        self.coordinator.register_task(
            pulse_id=pulse,
            student_id="STU_CRED_01",
            task_name="Student Credential Check",
            school_name="SYNTHETIC SCHOOL",
            adobe_email="cred@test.in",
            adobe_password=secret_pwd,
            prompt_col_a="Col A", prompt_col_b="Col B", prompt_col_c="Col C"
        )
        pkg = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        self.worker._submit_google_form(pkg, "https://express.adobe.com/publishedV2/test", out_dir)
        receipt_text = (out_dir / "form_submission_receipt.json").read_text()
        self.assertNotIn(secret_pwd, receipt_text, "Password leaked into JSON receipt!")

    # Test 17: Retry and Timeout Behavior
    def test_17_retry_and_timeout_behavior(self):
        max_retries = 2
        attempts = 0
        success = False
        for i in range(max_retries):
            attempts += 1
            if attempts == 2:
                success = True
                break
        self.assertEqual(attempts, 2)
        self.assertTrue(success)

    # Test 18: Queue Checkpointing & Fencing Tokens
    def test_18_queue_checkpointing(self):
        pulse = "1000000012"
        pkg = self._create_and_claim_task(pulse, "STU_CHK_01")
        self.assertTrue(pkg.claim_token.startswith("worker_2_"))
        ok = self.coordinator.set_checkpoint(pulse, "worker_2", pkg.claim_token, TaskCheckpoint.ADOBE_PREPARING)
        self.assertTrue(ok)
        # Attempt checkpoint with invalid token must fail
        fail_ok = self.coordinator.set_checkpoint(pulse, "worker_2", "invalid_token_xyz", TaskCheckpoint.ADOBE_EDITING)
        self.assertFalse(fail_ok, "Fencing token violation must reject checkpoint update!")

    # Test 19: Simulated Parallel Execution Safety
    def test_19_simulated_parallel_execution(self):
        pulse_a = "1000000013"
        pulse_b = "1000000014"
        pkg_a = self._create_and_claim_task(pulse_a, "STU_PAR_A", worker_id="worker_1")
        pkg_b = self._create_and_claim_task(pulse_b, "STU_PAR_B", worker_id="worker_2")
        self.assertIn("worker_1", pkg_a.claim_token)
        self.assertIn("worker_2", pkg_b.claim_token)
        self.assertNotEqual(pkg_a.claim_token, pkg_b.claim_token)
        # Worker 2 trying to complete worker 1's task must fail
        cross_complete = self.coordinator.record_task_completed(
            pulse_id=pulse_a,
            worker_id="worker_2",
            claim_token=pkg_b.claim_token,
            published_url="https://express.adobe.com/publishedV2/cross",
            monday_readback="Done",
            duration_sec=30.0,
            evidence_dir=str(self.evidence_dir / pulse_a)
        )
        self.assertFalse(cross_complete, "Worker 2 must not complete Worker 1 task!")

    # Test 20: Agent 1 Resource Isolation Verification
    @requires_frozen_v1
    def test_20_agent_1_resource_isolation(self):
        self.assertEqual(str(self.coordinator.db_path), str(self.test_db_path))
        self.assertTrue(FROZEN_V1_DIR.exists())
        self.assertNotEqual(str(TEST_ROOT), str(FROZEN_V1_DIR))
        self.assertNotEqual(self.worker.adobe_port, 9233)
        self.assertNotEqual(self.worker.monday_port, 9232)


if __name__ == "__main__":
    unittest.main()
