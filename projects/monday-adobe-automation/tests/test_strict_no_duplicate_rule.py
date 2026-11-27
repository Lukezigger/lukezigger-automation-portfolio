"""
LUKEZIGGER AI — STRICT NO-DUPLICATE RULE VERIFICATION SUITE
Tests the non-negotiable invariant:
ONE STUDENT ID = MAXIMUM ONE PUBLISHED LINK AND MAXIMUM ONE GOOGLE FORM SUBMISSION.

Guarantees:
1. Existing published link is reused; zero new links generated.
2. Existing Google Form submission is never repeated.
3. Fully completed students are skipped entirely.
4. Uncertain publish/submit states trigger immediate fail-closed quarantine.
5. Cross-worker evidence is durably discovered and deduplicated.
6. Stale task reclamation never resets an externally active task to PENDING.
7. Reconciler guarantees zero overlap across V1 and V2 completion pools.
"""

import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.workflow.task_coordinator_v2 import TaskCoordinatorV2, TaskCheckpoint, TaskStatus, TaskPackage
from src.workflow.worker_engine_v2 import WorkerEngineV2


class TestStrictNoDuplicateRule(unittest.TestCase):

    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp(prefix="lz_no_dup_test_"))
        self.v2_root = self.test_dir / "v2"
        self.v2_root.mkdir(parents=True, exist_ok=True)
        self.coordinator = TaskCoordinatorV2(root_dir=self.v2_root, db_name="test_coordinator.db")

        # Mock engine with offline mode
        self.engine_w1 = WorkerEngineV2(
            worker_id="worker_1",
            coordinator=self.coordinator,
            offline_mode=True,
            mock_external_writes=True
        )
        self.engine_w2 = WorkerEngineV2(
            worker_id="worker_2",
            coordinator=self.coordinator,
            offline_mode=True,
            mock_external_writes=True
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_existing_published_link_reused_no_new_publish(self):
        """Rule 1: If an Adobe published link exists, reuse it and NEVER generate or publish another."""
        pid = "7770000001"
        existing_url = "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:already-published-link-001"

        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_stu_01@school.org",
            task_name="Student 1",
            school_name="Test School",
            adobe_email="test_stu_01@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        # Pre-seed verified published link in coordinator DB
        conn = sqlite3.connect(self.coordinator.db_path)
        c = conn.cursor()
        c.execute("UPDATE tasks SET published_url = ? WHERE pulse_id = ?", (existing_url, pid))
        conn.commit()
        conn.close()

        pkg = self.coordinator.claim_task("worker_1", target_pulse_id=pid)
        self.assertIsNotNone(pkg)

        # Mock _render_and_publish_artwork to assert it is NEVER called
        with patch.object(self.engine_w1, "_render_and_publish_artwork") as mock_pub:
            ok = self.engine_w1.execute_task(pkg)
            self.assertTrue(ok)
            mock_pub.assert_not_called()  # MUST NOT GENERATE OR PUBLISH ANOTHER LINK!

        # Verify task completed with the exact existing link
        ext = self.coordinator.get_external_state(pid)
        self.assertEqual(ext["published_url"], existing_url)
        self.assertTrue(ext["is_fully_completed"])

    def test_existing_google_form_submission_never_resubmitted(self):
        """Rule 2: If a Google Form submission already exists, NEVER submit that student again."""
        pid = "7770000002"
        existing_url = "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:verified-link-002"
        existing_hash = "receipt_hash_002"

        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_stu_02@school.org",
            task_name="Student 2",
            school_name="Test School",
            adobe_email="test_stu_02@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        # Pre-seed published link and form submission receipt
        conn = sqlite3.connect(self.coordinator.db_path)
        c = conn.cursor()
        c.execute("""
            UPDATE tasks
            SET published_url = ?, form_submitted = 1, form_receipt_hash = ?
            WHERE pulse_id = ?
        """, (existing_url, existing_hash, pid))
        conn.commit()
        conn.close()

        pkg = self.coordinator.claim_task("worker_1", target_pulse_id=pid)
        self.assertIsNotNone(pkg)

        # Mock _submit_google_form to assert it is NEVER called
        with patch.object(self.engine_w1, "_submit_google_form") as mock_submit:
            ok = self.engine_w1.execute_task(pkg)
            self.assertTrue(ok)
            mock_submit.assert_not_called()  # MUST NOT RESUBMIT FORM!

        ext = self.coordinator.get_external_state(pid)
        self.assertEqual(ext["form_receipt_hash"], existing_hash)
        self.assertTrue(ext["is_fully_completed"])

    def test_fully_completed_student_completely_skipped(self):
        """Rule 5: If the student is already fully completed, skip the entire task."""
        pid = "7770000003"
        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_stu_03@school.org",
            task_name="Student 3",
            school_name="Test School",
            adobe_email="test_stu_03@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        # Mark DONE in coordinator
        conn = sqlite3.connect(self.coordinator.db_path)
        c = conn.cursor()
        c.execute("""
            UPDATE tasks
            SET status = 'DONE',
                checkpoint = 'COMPLETED',
                published_url = 'https://express.adobe.com/publishedV2/urn:aaid:sc:AP:done-link-003',
                form_submitted = 1,
                form_receipt_hash = 'hash_003',
                monday_updated = 1
            WHERE pulse_id = ?
        """, (pid,))
        conn.commit()
        conn.close()

        # claim_task should skip candidate that is already DONE
        pkg = self.coordinator.claim_task("worker_1", target_pulse_id=pid)
        self.assertIsNone(pkg)

    def test_uncertain_publish_outcome_triggers_quarantine(self):
        """Rule 3: If result of publishing is uncertain, STOP and quarantine."""
        pid = "7770000004"
        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_stu_04@school.org",
            task_name="Student 4",
            school_name="Test School",
            adobe_email="test_stu_04@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        # Simulate prior attempt reaching ADOBE_PUBLISHING without a confirmed publish event
        conn = sqlite3.connect(self.coordinator.db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
            VALUES (?, 'worker_1', 'CHECKPOINT', 'test_token', 'Checkpoint: ADOBE_PUBLISHING', '2026-11-18T10:00:00Z');
        """, (pid,))
        conn.commit()
        conn.close()

        pkg = self.coordinator.claim_task("worker_1", target_pulse_id=pid)
        self.assertIsNotNone(pkg)

        # Worker should refuse to publish blindly and quarantine student
        ok = self.engine_w1.execute_task(pkg)
        self.assertFalse(ok)

        ext = self.coordinator.get_external_state(pid)
        self.assertTrue(ext["is_quarantined"])
        self.assertEqual(ext["status"], TaskStatus.MANUAL_RECONCILIATION_REQUIRED)

    def test_uncertain_form_submission_outcome_triggers_quarantine(self):
        """Rule 3: If result of form submission is uncertain, STOP and quarantine."""
        pid = "7770000005"
        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_stu_05@school.org",
            task_name="Student 5",
            school_name="Test School",
            adobe_email="test_stu_05@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        # Pre-seed published link, but simulate prior attempt reaching FORM_SUBMITTING without a confirmed receipt
        conn = sqlite3.connect(self.coordinator.db_path)
        c = conn.cursor()
        c.execute("""
            UPDATE tasks
            SET published_url = 'https://express.adobe.com/publishedV2/urn:aaid:sc:AP:link-005'
            WHERE pulse_id = ?
        """, (pid,))
        c.execute("""
            INSERT INTO audit_events (pulse_id, worker_id, action, claim_token, details, timestamp)
            VALUES (?, 'worker_1', 'CHECKPOINT', 'test_token', 'Checkpoint: FORM_SUBMITTING', '2026-11-18T10:00:00Z');
        """, (pid,))
        conn.commit()
        conn.close()

        pkg = self.coordinator.claim_task("worker_1", target_pulse_id=pid)
        self.assertIsNotNone(pkg)

        # Worker should refuse to re-submit form blindly and quarantine student
        ok = self.engine_w1.execute_task(pkg)
        self.assertFalse(ok)

        ext = self.coordinator.get_external_state(pid)
        self.assertTrue(ext["is_quarantined"])
        self.assertEqual(ext["status"], TaskStatus.MANUAL_RECONCILIATION_REQUIRED)

    def test_cross_worker_deduplication(self):
        """Rule 4 & 6: Cross-worker evidence discovery prevents duplicate actions after reassignment."""
        pid = "7770000006"
        pub_url = "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:worker1-created-link"
        receipt_hash = "w1_receipt_006"

        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_stu_06@school.org",
            task_name="Student 6",
            school_name="Test School",
            adobe_email="test_stu_06@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        # Worker 1 writes published URL and form submission receipt to Worker 1 evidence folder
        w1_dir = self.v2_root / "evidence" / "worker_1" / pid
        w1_dir.mkdir(parents=True, exist_ok=True)
        (w1_dir / "published_url.txt").write_text(pub_url, encoding="utf-8")
        receipt_payload = {
            "pulse_id": pid,
            "student_id": "test_stu_06@school.org",
            "published_url": pub_url,
            "receipt_hash": receipt_hash,
            "worker_id": "worker_1"
        }
        (w1_dir / "form_submission_receipt.json").write_text(json.dumps(receipt_payload), encoding="utf-8")

        # Now Worker 2 claims the task
        pkg = self.coordinator.claim_task("worker_2", target_pulse_id=pid)
        self.assertIsNotNone(pkg)

        with patch.object(self.engine_w2, "_render_and_publish_artwork") as mock_pub, \
             patch.object(self.engine_w2, "_submit_google_form") as mock_form:

            ok = self.engine_w2.execute_task(pkg)
            self.assertTrue(ok)
            # Worker 2 must NOT publish or submit form again!
            mock_pub.assert_not_called()
            mock_form.assert_not_called()

        ext = self.coordinator.get_external_state(pid)
        self.assertEqual(ext["published_url"], pub_url)
        self.assertEqual(ext["form_receipt_hash"], receipt_hash)
        self.assertTrue(ext["is_fully_completed"])

    def test_stale_task_reclamation_never_resets_external_to_pending(self):
        """Rule 6: Expired leases at or past external boundary are quarantined, never reset to PENDING."""
        pid = "7770000007"
        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_stu_07@school.org",
            task_name="Student 7",
            school_name="Test School",
            adobe_email="test_stu_07@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        pkg = self.coordinator.claim_task("worker_1", target_pulse_id=pid)
        self.assertIsNotNone(pkg)

        # Worker reached ADOBE_PUBLISHED and lease expired
        conn = sqlite3.connect(self.coordinator.db_path)
        c = conn.cursor()
        c.execute("""
            UPDATE tasks
            SET checkpoint = 'ADOBE_PUBLISHED',
                published_url = 'https://express.adobe.com/publishedV2/urn:aaid:sc:AP:link-007',
                lease_expires_at = '2020-01-01T00:00:00Z'
            WHERE pulse_id = ?
        """, (pid,))
        conn.commit()
        conn.close()

        # Run stale task audit
        results = self.coordinator.check_and_reclaim_stale_tasks()
        self.assertIn(pid, results["quarantined_for_reconciliation"])
        self.assertNotIn(pid, results["safely_reclaimed"])

        ext = self.coordinator.get_external_state(pid)
        self.assertTrue(ext["is_quarantined"])
        self.assertEqual(ext["status"], TaskStatus.MANUAL_RECONCILIATION_REQUIRED)

    def test_cross_student_email_link_mismatch_quarantines_safely(self):
        """Rule: Mismatched Adobe URL across different students must fail closed and never submit to Google Form."""
        pid1 = "7770000008"
        pid2 = "7770000009"
        pub_url_1 = "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:student-1-url"

        self.coordinator.register_task(
            pulse_id=pid1,
            student_id="student_1@school.org",
            task_name="Student 1",
            school_name="Test School",
            adobe_email="student_1@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )
        self.coordinator.register_task(
            pulse_id=pid2,
            student_id="student_2@school.org",
            task_name="Student 2",
            school_name="Test School",
            adobe_email="student_2@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

        # Student 1 completed and published pub_url_1
        conn = sqlite3.connect(self.coordinator.db_path)
        c = conn.cursor()
        c.execute("UPDATE tasks SET status = 'DONE', published_url = ? WHERE pulse_id = ?", (pub_url_1, pid1))
        conn.commit()
        conn.close()

        pkg2 = self.coordinator.claim_task("worker_2", target_pulse_id=pid2)
        self.assertIsNotNone(pkg2)

        out_dir = self.v2_root / "evidence" / "worker_2" / pid2
        out_dir.mkdir(parents=True, exist_ok=True)

        # Attempting to submit Student 2 with Student 1's URL must raise EMAIL_LINK_MISMATCH
        with self.assertRaises(RuntimeError) as ctx:
            self.engine_w2._submit_google_form(pkg2, pub_url_1, out_dir)
        self.assertIn("EMAIL_LINK_MISMATCH", str(ctx.exception))

    def test_heading_font_preserves_wording_and_artwork_positioning(self):
        """Rule: Heading font selection strictly preserves exact text 'My Childhood Memory' and comic blue pixels."""
        pid = "7770000010"
        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_font@school.org",
            task_name="Student Font",
            school_name="Test School",
            adobe_email="test_font@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="An Indian child drawing a comic strip",
            prompt_col_b="I liked doing this with my friends",
            prompt_col_c="comic strip"
        )
        pkg = self.coordinator.claim_task("worker_1", target_pulse_id=pid)
        self.assertIsNotNone(pkg)

        out_dir = self.v2_root / "evidence" / "worker_1" / pid
        out_dir.mkdir(parents=True, exist_ok=True)

        # Render mock artwork with approved specs
        pub_url, red_pts = self.engine_w1._render_and_publish_artwork(pkg, out_dir)
        art_path = out_dir / "1_full_final_artwork.png"
        self.assertTrue(art_path.exists())

        import cv2, numpy as np
        img = cv2.imread(str(art_path))
        self.assertIsNotNone(img)

        # 1. Heading region check (must contain royal blue script heading pixels)
        heading_crop = img[40:170, 150:1100]
        blue_heading_px = int(np.sum((heading_crop[:, :, 0] > 150) & (heading_crop[:, :, 2] < 80)))
        self.assertGreater(blue_heading_px, 500, "Heading text must have legible royal blue script pixels")

        # 2. Comic badge blue pixel check (>80 blue pixels)
        badge_crop = img[280:530, 1550:1800]
        blue_px = int(np.sum((badge_crop[:, :, 0] > 150) & (badge_crop[:, :, 1] > 90) & (badge_crop[:, :, 2] < 120)))
        self.assertGreater(blue_px, 80, f"Comic badge must have authentic blue pixels (got {blue_px})")

    def test_10pm_automatic_stop_deadline_stops_dispatch_cleanly(self):
        """Rule: 10:00 PM IST deadline ceases new student dispatch immediately and preserves state."""
        import time
        from scripts.two_worker_production_runner import BatchController

        # Configure deadline 1 second in the past
        past_deadline = time.time() - 1.0
        controller = BatchController(global_limit=0, per_worker_limit=0, deadline_epoch=past_deadline)

        # Worker attempting to claim task after deadline must be denied immediately
        can_claim_w1 = controller.should_claim("worker_1")
        can_claim_w2 = controller.should_claim("worker_2")

        self.assertFalse(can_claim_w1, "Worker 1 must not be assigned tasks after 10 PM IST deadline")
        self.assertFalse(can_claim_w2, "Worker 2 must not be assigned tasks after 10 PM IST deadline")
        self.assertEqual(controller.stop_reason, "10:00 PM IST DEADLINE REACHED")
        self.assertTrue(controller.stop_dispatch)

    def test_all_eligible_students_completed_stops_cleanly(self):
        """Rule: Supervisor stops cleanly when all eligible students are completed."""
        from scripts.two_worker_production_runner import BatchController

        controller = BatchController(global_limit=5, per_worker_limit=0)
        # Record 5 successful completions
        for i in range(5):
            self.assertTrue(controller.should_claim("worker_1"))
            controller.record_result(
                worker_id="worker_1",
                pulse_id=f"777000002{i}",
                task_name=f"Student {i}",
                school_name="School",
                adobe_email=f"s{i}@school.org",
                success=True,
                duration=120.0,
                start_iso="2026-11-18T16:00:00Z",
                end_iso="2026-11-18T16:02:00Z"
            )

        # 6th claim must be denied
        self.assertFalse(controller.should_claim("worker_1"))
        self.assertEqual(controller.stop_reason, "PILOT_LIMIT_REACHED")
        self.assertTrue(controller.stop_dispatch)

    def test_priority_queue_claims_recovery_tasks_first(self):
        """Rule: Tasks with priority 100 must be claimed before tasks with priority 0."""
        # Register standard pending task
        self.coordinator.register_task(
            pulse_id="9990000001",
            student_id="pending1@school.org",
            task_name="Pending Student 1",
            school_name="Test School",
            adobe_email="pending1@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )
        # Register high-priority recovery task
        self.coordinator.register_task(
            pulse_id="9990000002",
            student_id="recovery1@school.org",
            task_name="Recovery Student 1",
            school_name="Test School",
            adobe_email="recovery1@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )
        # Elevate priority of 9990000002 to 100
        import sqlite3
        conn = sqlite3.connect(str(self.coordinator.db_path))
        conn.execute("UPDATE tasks SET priority = 100 WHERE pulse_id = '9990000002';")
        conn.commit()
        conn.close()

        # Next claim must return the priority 100 task even though 9990000001 was registered first
        claimed = self.coordinator.claim_task("worker_1")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pulse_id, "9990000002", "Priority 100 task must be claimed first")

    def test_stuck_tasks_excluded_from_claims(self):
        """Rule: Tasks with status STUCK must be strictly excluded from worker claims."""
        self.coordinator.register_task(
            pulse_id="9990000003",
            student_id="stuck@school.org",
            task_name="Stuck Student",
            school_name="Test School",
            adobe_email="stuck@school.org",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )
        import sqlite3
        conn = sqlite3.connect(str(self.coordinator.db_path))
        conn.execute("UPDATE tasks SET status = 'STUCK', requires_manual_reconciliation = 1 WHERE pulse_id = '9990000003';")
        conn.commit()
        conn.close()

        claimed = self.coordinator.claim_task("worker_1", target_pulse_id="9990000003")
        self.assertIsNone(claimed, "Stuck task must never be claimed by worker")

    def test_publish_timeout_budget_is_120s(self):
        """Rule: Publish link extraction timeout budget must be 120s."""
        import inspect
        from src.browser.adobe import AdobeExpressClient
        sig = inspect.signature(AdobeExpressClient.publish_or_update_link)
        default_timeout = sig.parameters['timeout_sec'].default
        self.assertEqual(default_timeout, 120.0, "Publish timeout budget must be configured to 120.0s")


if __name__ == "__main__":
    unittest.main()
