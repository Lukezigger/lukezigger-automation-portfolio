import os
import sys
import time
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from src.workflow.task_coordinator_v2 import TaskCoordinatorV2, TaskCheckpoint, TaskStatus
from scripts.two_worker_production_runner import BatchController

class Test10PMDrainBehavior(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp(prefix="lz_10pm_test_"))
        self.coordinator = TaskCoordinatorV2(root_dir=self.test_dir, db_name="test_10pm_coord.db")
        
        # Seed test tasks
        for i in range(1, 5):
            self.coordinator.register_task(
                pulse_id=f"999000000{i}",
                student_id=f"student_{i}@test.org",
                task_name=f"Student {i}",
                school_name="Test School",
                adobe_email=f"student_{i}@test.org",
                adobe_password="<TEST_PASSWORD>",
                prompt_col_a="Prompt A",
                prompt_col_b="Prompt B",
                prompt_col_c="Prompt C"
            )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_deadline_stops_new_task_claims(self):
        """At deadline: should_claim() returns False, coordinator enters DRAINING mode, claim_task returns None."""
        now = time.time()
        # Set deadline in the past
        past_deadline = now - 10.0
        controller = BatchController(deadline_epoch=past_deadline, coordinator=self.coordinator)
        
        # Worker 1 checks should_claim
        can_claim = controller.should_claim("worker_1")
        self.assertFalse(can_claim, "Must not allow claims after deadline")
        self.assertEqual(controller.shutdown_mode, "DRAIN_SAFE_SHUTDOWN")
        self.assertEqual(controller.stop_reason, "10:00 PM IST DEADLINE REACHED")
        self.assertTrue(self.coordinator.is_draining(), "Coordinator must be in DRAINING mode")
        
        # Coordinator directly blocks claims
        claimed = self.coordinator.claim_task("worker_1")
        self.assertIsNone(claimed, "Coordinator in draining mode must return None")

    def test_02_inflight_tasks_complete_safely_past_deadline(self):
        """In-flight tasks claimed before deadline must be allowed to complete safely after deadline."""
        now = time.time()
        # Deadline is 1 second in the future
        future_deadline = now + 1.0
        controller = BatchController(deadline_epoch=future_deadline, coordinator=self.coordinator)
        
        # Claim task before deadline
        can_claim = controller.should_claim("worker_1")
        self.assertTrue(can_claim)
        task = self.coordinator.claim_task("worker_1")
        self.assertIsNotNone(task)
        controller.record_claim_success("worker_1", task.pulse_id)
        
        # Advance past deadline
        time.sleep(1.2)
        self.assertTrue(time.time() >= controller.deadline_epoch)
        
        # Next claim check triggers deadline drain
        self.assertFalse(controller.should_claim("worker_2"), "Worker 2 (idle) must not claim after deadline")
        self.assertIn(task.pulse_id, controller.active_tasks_at_10pm, "In-flight task must be recorded as active at 10 PM")
        
        # In-flight task finishes its complete workflow
        self.coordinator.record_task_completed(
            pulse_id=task.pulse_id,
            worker_id="worker_1",
            claim_token=task.claim_token,
            published_url="https://express.adobe.com/publishedV2/urn:aaid:sc:AP:test-link-001",
            monday_readback="Done",
            duration_sec=5.0,
            evidence_dir=str(self.test_dir)
        )
        controller.record_result(
            worker_id="worker_1",
            pulse_id=task.pulse_id,
            task_name=task.task_name,
            school_name=task.school_name,
            adobe_email=task.adobe_email,
            success=True,
            duration=5.0,
            start_iso="2026-11-19T14:50:00Z",
            end_iso="2026-11-19T14:50:05Z",
            published_url="https://express.adobe.com/publishedV2/urn:aaid:sc:AP:test-link-001",
            form_receipt="test_hash_001",
            monday_done=True
        )
        
        self.assertIn(task.pulse_id, controller.active_tasks_finished_after_10pm, "Must track task completed after deadline")
        ext = self.coordinator.get_external_state(task.pulse_id)
        self.assertTrue(ext["is_fully_completed"], "Task must be marked fully completed")

    def test_03_idle_worker_exits_immediately(self):
        """Idle workers without active tasks stop immediately at the deadline."""
        now = time.time()
        controller = BatchController(deadline_epoch=now - 5.0, coordinator=self.coordinator)
        
        self.assertFalse(controller.should_claim("worker_1"))
        self.assertFalse(controller.should_claim("worker_2"))
        self.assertEqual(len(controller.currently_active), 0)

    def test_04_uncertain_external_submissions_quarantined_during_drain(self):
        """If an in-flight task cannot finish safely, preserve exact checkpoint and quarantine."""
        task = self.coordinator.claim_task("worker_1")
        self.assertIsNotNone(task)
        
        # Task reaches ADOBE_PUBLISHING but hits timeout
        self.coordinator.set_checkpoint(task.pulse_id, "worker_1", task.claim_token, TaskCheckpoint.ADOBE_PUBLISHING)
        self.coordinator.quarantine_student(
            pulse_id=task.pulse_id,
            worker_id="worker_1",
            claim_token=task.claim_token,
            reason="Publish timeout during 10 PM drain"
        )
        
        ext = self.coordinator.get_external_state(task.pulse_id)
        self.assertTrue(ext["is_quarantined"], "Must be quarantined")
        self.assertEqual(ext["checkpoint"], TaskCheckpoint.ADOBE_PUBLISHING)

    def test_05_safe_restart_resumes_only_eligible_tasks(self):
        """On restart, completed tasks are skipped, quarantined tasks require reconciliation, and only PENDING tasks run."""
        # Task 1 is DONE
        t1 = self.coordinator.claim_task("worker_1", target_pulse_id="9990000001")
        self.coordinator.record_task_completed(
            pulse_id="9990000001",
            worker_id="worker_1",
            claim_token=t1.claim_token,
            published_url="https://express.adobe.com/publishedV2/urn:aaid:sc:AP:restart-done-001",
            monday_readback="Done",
            duration_sec=5.0,
            evidence_dir=str(self.test_dir)
        )
        
        # Task 2 is Quarantined
        t2 = self.coordinator.claim_task("worker_2", target_pulse_id="9990000002")
        self.coordinator.quarantine_student("9990000002", "worker_2", t2.claim_token, "Needs reconciliation")
        
        # New coordinator instance (restart simulation)
        new_coord = TaskCoordinatorV2(root_dir=self.test_dir, db_name="test_10pm_coord.db")
        new_coord.set_drain_mode(False) # Fresh restart
        
        # Next claim should be Task 3 (skipping completed Task 1 and quarantined Task 2)
        next_task = new_coord.claim_task("worker_1")
        self.assertIsNotNone(next_task)
        self.assertEqual(next_task.pulse_id, "9990000003", "Must claim next eligible PENDING task")

if __name__ == "__main__":
    unittest.main()
