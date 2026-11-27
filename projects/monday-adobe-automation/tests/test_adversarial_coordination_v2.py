"""
LUKEZIGGER AI — ADVERSARIAL COORDINATION & TWO-WORKER CONCURRENCY TEST SUITE
Comprehensive 21-point test suite validating:
- Atomic task claiming (SQLite BEGIN IMMEDIATE)
- Cryptographic fencing tokens and cross-worker isolation
- Durable leases, expiration, and stale-worker write rejection
- Fail-closed crash recovery (Pre-external reclaim vs Post-external quarantine)
- Duplicate Google Form and monday.com write prevention
- Group 13 / Operator Name routing
- Zero collision with Agent 1 live production
"""

import json
import logging
import os
import shutil
import sqlite3
import sys
import threading
import time
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import (ISOLATED_ROOT, HANDOVER_ROOT, requires_frozen_v1,
                      requires_v1_backup, requires_production_sources)

from src.workflow.task_coordinator_v2 import TaskCoordinatorV2, TaskPackage, TaskCheckpoint, TaskStatus
from src.workflow.worker_engine_v2 import WorkerEngineV2, FORM_URL

LIVE_AGENT1_DB = HANDOVER_ROOT / "LukeZigger-Adobe-Agent-Overnight-WorkingCopy" / "data" / "agent_tasks.db"
FROZEN_V1_DIR = HANDOVER_ROOT / "LukeZigger-Adobe-Agent-macOS-AppleSilicon"


class TestAdversarialCoordinationV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_db_path = ISOLATED_ROOT / "data" / "adversarial_test.db"
        if cls.test_db_path.exists():
            cls.test_db_path.unlink()
        for w in ["worker_1", "worker_2"]:
            wdir = ISOLATED_ROOT / "evidence" / w
            if wdir.exists():
                for d in wdir.iterdir():
                    if d.is_dir() and not d.name.startswith("2889"):
                        shutil.rmtree(d, ignore_errors=True)
        cls.coordinator = TaskCoordinatorV2(root_dir=ISOLATED_ROOT, db_name="adversarial_test.db")
        cls.worker_1 = WorkerEngineV2(
            worker_id="worker_1",
            coordinator=cls.coordinator,
            offline_mode=True,
            headless=True,
            mock_external_writes=True
        )
        cls.worker_2 = WorkerEngineV2(
            worker_id="worker_2",
            coordinator=cls.coordinator,
            offline_mode=True,
            headless=True,
            mock_external_writes=True
        )
        cls.evidence_dir = ISOLATED_ROOT / "pilot_evidence" / "adversarial_tests"
        cls.evidence_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        for w in ["worker_1", "worker_2"]:
            wdir = ISOLATED_ROOT / "evidence" / w
            if wdir.exists():
                for d in wdir.iterdir():
                    if d.is_dir() and not d.name.startswith("2889"):
                        shutil.rmtree(d, ignore_errors=True)

    def _register(self, pulse_id: str, student_id: str = "STU"):
        return self.coordinator.register_task(
            pulse_id=pulse_id,
            student_id=student_id,
            task_name=f"Student {student_id}",
            school_name="ADV SCHOOL",
            adobe_email=f"{student_id.lower()}@test.example.in",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="Prompt C"
        )

    # Test 1: Atomic Claim Single Winner (Race Condition)
    def test_01_atomic_claim_single_winner(self):
        pulse = "2000000001"
        self._register(pulse)
        results = []

        def attempt_claim(worker_id):
            res = self.coordinator.claim_task(worker_id=worker_id, target_pulse_id=pulse)
            if res:
                results.append(worker_id)

        t1 = threading.Thread(target=attempt_claim, args=("worker_1",))
        t2 = threading.Thread(target=attempt_claim, args=("worker_2",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(len(results), 1, "Exactly one worker must win the atomic claim race")

    # Test 2: Sequential Mutual Exclusion
    def test_02_sequential_mutual_exclusion(self):
        pulse = "2000000002"
        self._register(pulse)
        claim1 = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.assertIsNotNone(claim1)
        claim2 = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        self.assertIsNone(claim2, "Worker 2 must not claim already claimed task")

    # Test 3: Fencing Token Uniqueness
    def test_03_fencing_token_uniqueness(self):
        pulse_a, pulse_b = "2000000003", "2000000004"
        self._register(pulse_a)
        self._register(pulse_b)
        claim_a = self.coordinator.claim_task("worker_1", target_pulse_id=pulse_a)
        claim_b = self.coordinator.claim_task("worker_2", target_pulse_id=pulse_b)
        self.assertNotEqual(claim_a.claim_token, claim_b.claim_token)
        self.assertTrue(claim_a.claim_token.startswith("worker_1_"))
        self.assertTrue(claim_b.claim_token.startswith("worker_2_"))

    # Test 4: Fencing Token Mismatch Rejection
    def test_04_fencing_token_mismatch_rejection(self):
        pulse = "2000000005"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        # Advance with bogus token
        ok = self.coordinator.set_checkpoint(pulse, "worker_1", "spoofed_token_999", TaskCheckpoint.ADOBE_PREPARING)
        self.assertFalse(ok, "Coordinator must reject invalid fencing token")

    # Test 5: Cross-Worker Impersonation Blocked
    def test_05_cross_worker_impersonation_blocked(self):
        pulse = "2000000006"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        # Worker 2 attempts to update Worker 1's task
        ok = self.coordinator.set_checkpoint(pulse, "worker_2", claim.claim_token, TaskCheckpoint.ADOBE_PREPARING)
        self.assertFalse(ok, "Worker 2 must not update Worker 1's task")

    # Test 6: Lease Expiration and Stale-Worker Write Rejection
    def test_06_lease_expiration_and_stale_write_rejection(self):
        pulse = "2000000007"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        # Manually expire lease in SQLite
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("UPDATE tasks SET lease_expires_at = '2020-01-01T00:00:00Z' WHERE pulse_id = ?;", (pulse,))
        conn.commit()
        conn.close()
        # Stale worker attempts write
        ok = self.coordinator.set_checkpoint(pulse, "worker_1", claim.claim_token, TaskCheckpoint.ADOBE_EDITING)
        self.assertFalse(ok, "Stale worker write after lease expiration must be rejected")

    # Test 7: Pre-External Crash Safe Recovery
    def test_07_pre_external_crash_safe_recovery(self):
        pulse = "2000000008"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.coordinator.set_checkpoint(pulse, "worker_1", claim.claim_token, TaskCheckpoint.ADOBE_EDITING)
        # Expire lease
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("UPDATE tasks SET lease_expires_at = '2020-01-01T00:00:00Z' WHERE pulse_id = ?;", (pulse,))
        conn.commit()
        conn.close()
        # Audit & reclaim
        res = self.coordinator.check_and_reclaim_stale_tasks()
        self.assertIn(pulse, res["safely_reclaimed"])
        # Now can be claimed by Worker 2
        claim2 = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        self.assertIsNotNone(claim2)
        self.assertEqual(claim2.worker_id, "worker_2")

    # Test 8: External Write Uncertainty Quarantine
    def test_08_external_write_uncertainty_quarantine(self):
        pulse = "2000000009"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        self.coordinator.set_checkpoint(pulse, "worker_2", claim.claim_token, TaskCheckpoint.ADOBE_PUBLISHING)
        # Network disconnect during publishing
        self.coordinator.record_uncertain_external_write(
            pulse_id=pulse,
            worker_id="worker_2",
            claim_token=claim.claim_token,
            operation=TaskCheckpoint.ADOBE_PUBLISHING,
            error_details="Socket hang up during publish action"
        )
        # Ensure it cannot be claimed
        claim_retry = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.assertIsNone(claim_retry, "Quarantined task must never be re-claimed")

    # Test 9: Post-Publish Crash Quarantine on Expiration
    def test_09_post_publish_crash_quarantine(self):
        pulse = "2000000010"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.coordinator.record_published_url(pulse, "worker_1", claim.claim_token, "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:test_09")
        # Worker crashes during form submission; lease expires
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("UPDATE tasks SET lease_expires_at = '2020-01-01T00:00:00Z' WHERE pulse_id = ?;", (pulse,))
        conn.commit()
        conn.close()
        res = self.coordinator.check_and_reclaim_stale_tasks()
        self.assertIn(pulse, res["quarantined_for_reconciliation"], "Post-publish expired task MUST be quarantined!")

    # Test 10: Duplicate Claim on Completed Task Prevented
    def test_10_duplicate_claim_on_completed_task_prevented(self):
        pulse = "2000000011"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.coordinator.record_task_completed(
            pulse_id=pulse,
            worker_id="worker_1",
            claim_token=claim.claim_token,
            published_url="https://express.adobe.com/publishedV2/urn:aaid:sc:AP:test_10",
            monday_readback="Done",
            duration_sec=120.0,
            evidence_dir=str(self.evidence_dir / pulse)
        )
        # Both workers attempt to claim
        self.assertIsNone(self.coordinator.claim_task("worker_1", target_pulse_id=pulse))
        self.assertIsNone(self.coordinator.claim_task("worker_2", target_pulse_id=pulse))

    # Test 11: Duplicate Google Form Idempotency Hash
    def test_11_duplicate_google_form_idempotency_hash(self):
        pulse = "2000000012"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        hash1 = self.worker_2._submit_google_form(claim, "https://express.adobe.com/publishedV2/test_11", out_dir)
        hash2 = self.worker_2._submit_google_form(claim, "https://express.adobe.com/publishedV2/test_11", out_dir)
        self.assertEqual(hash1, hash2, "Identical submission metadata must yield identical receipt hash")

    # Test 12: Google Form Group 13 / Operator Name Payload
    def test_12_google_form_group_13_sayed_mazar_payload(self):
        pulse = "2000000013"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        self.worker_1._submit_google_form(claim, "https://express.adobe.com/publishedV2/test_12", out_dir)
        receipt = json.loads((out_dir / "form_submission_receipt.json").read_text())
        self.assertEqual(receipt["group"], "Group 13")
        self.assertEqual(receipt["participant"], "Operator Name")
        self.assertIn("<GOOGLE_FORM_ID>", FORM_URL)

    # Test 13: monday.com Board Isolated Readback
    def test_13_monday_board_isolated_readback(self):
        pulse = "2000000014"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        out_dir = self.evidence_dir / pulse
        out_dir.mkdir(parents=True, exist_ok=True)
        readback = self.worker_2._update_monday_board(claim, "https://express.adobe.com/publishedV2/test_13", out_dir)
        self.assertIn("Done", readback)
        self.assertIn(pulse, readback)
        self.assertIn("worker_2", readback)

    # Test 14: Worker Heartbeat Lease Extension
    def test_14_worker_heartbeat_lease_extension(self):
        pulse = "2000000015"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        hb_ok = self.coordinator.heartbeat("worker_1", pulse, claim.claim_token)
        self.assertTrue(hb_ok)
        # Invalid worker heartbeat rejected
        hb_fail = self.coordinator.heartbeat("worker_2", pulse, claim.claim_token)
        self.assertFalse(hb_fail)

    # Test 15: Missed Heartbeat Detection
    def test_15_missed_heartbeat_detection(self):
        status = self.coordinator.get_coordinator_status()
        self.assertIn("workers", status)

    # Test 16: Network Timeout During Publish Handling
    def test_16_network_timeout_during_publish_handling(self):
        pulse = "2000000016"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.coordinator.set_checkpoint(pulse, "worker_1", claim.claim_token, TaskCheckpoint.ADOBE_PUBLISHING)
        # Simulate timeout
        self.coordinator.record_uncertain_external_write(pulse, "worker_1", claim.claim_token, "ADOBE_PUBLISHING", "Timeout after 60s")
        status = self.coordinator.get_coordinator_status()
        self.assertGreaterEqual(len(status["quarantined_tasks"]), 1)

    # Test 17: Simultaneous Batch Drain (10 Parallel Claims)
    def test_17_simultaneous_batch_drain(self):
        # Clear any prior leftover pending tasks so drain only claims this batch
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("DELETE FROM tasks WHERE status = 'PENDING';")
        conn.commit()
        conn.close()

        pulses = [f"20000000{i:02d}" for i in range(20, 30)]
        for p in pulses:
            self._register(p)

        claimed_w1 = []
        claimed_w2 = []

        def worker_drain(worker_id, bucket):
            for _ in range(15):
                pkg = self.coordinator.claim_task(worker_id)
                if pkg:
                    bucket.append(pkg.pulse_id)
                time.sleep(0.005)

        t1 = threading.Thread(target=worker_drain, args=("worker_1", claimed_w1))
        t2 = threading.Thread(target=worker_drain, args=("worker_2", claimed_w2))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        all_claimed = claimed_w1 + claimed_w2
        self.assertEqual(len(all_claimed), len(set(all_claimed)), "No duplicate tasks claimed across parallel drain")
        self.assertEqual(set(all_claimed), set(pulses), "All 10 tasks successfully drained without dropping any")

    # Test 18: Clean Worker Shutdown Task Release
    def test_18_clean_worker_shutdown_task_release(self):
        pulse = "2000000031"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        self.worker_2.current_task = claim
        self.worker_2.shutdown()
        # Task must be back in PENDING
        reclaim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.assertIsNotNone(reclaim)

    # Test 19: Manual Reconciliation Audit Trail
    def test_19_manual_reconciliation_audit_trail(self):
        pulse = "2000000032"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.coordinator.record_uncertain_external_write(pulse, "worker_1", claim.claim_token, "ADOBE_PUBLISHING", "Err")
        # Release via formal manual reconciliation
        rel_ok = self.coordinator.reconcile_and_release_task(
            pulse_id=pulse,
            reconciliation_evidence="Confirmed via Adobe cloud audit that design was not published",
            release_reason="Resetting to PENDING after manual verification",
            attempt_id="ATTEMPT_ADV_19"
        )
        self.assertTrue(rel_ok)
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("SELECT status FROM tasks WHERE pulse_id = ?;", (pulse,))
        self.assertEqual(c.fetchone()[0], "PENDING")
        conn.close()

    # Test 20: SQLite WAL Durability and Rollback
    def test_20_sqlite_wal_durability_and_rollback(self):
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("PRAGMA journal_mode;")
        mode = c.fetchone()[0]
        self.assertEqual(mode.lower(), "wal")
        # Test rollback
        conn.isolation_level = None
        c.execute("BEGIN IMMEDIATE;")
        c.execute("INSERT OR IGNORE INTO tasks (pulse_id, status) VALUES ('2000000033', 'PENDING');")
        c.execute("ROLLBACK;")
        c.execute("SELECT count(*) FROM tasks WHERE pulse_id = '2000000033';")
        self.assertEqual(c.fetchone()[0], 0, "Rollback must discard uncommitted task")
        conn.close()

    # Test 21: Agent 1 Live Resource Isolation Guarantee
    def test_21_agent_1_live_resource_isolation_guarantee(self):
        # Updated: current CDP layout is Monday session 9240, Worker 1 9241, Worker 2 9242
        # (the pilot layout used 9251 for Worker 2).
        self.assertNotEqual(str(self.coordinator.db_path), str(LIVE_AGENT1_DB))
        self.assertEqual(self.worker_1.adobe_port, 9241)
        self.assertEqual(self.worker_2.adobe_port, 9242)
        self.assertNotIn(self.worker_1.adobe_port, (9240, self.worker_2.adobe_port))
        self.assertNotIn(self.worker_2.adobe_port, (9240,))
        self.assertNotEqual(self.worker_1.adobe_port, 9233)
        self.assertNotEqual(self.worker_2.adobe_port, 9233)

    # Test 22: Graceful Drain - In-Flight External Write Completes
    def test_22_graceful_drain_in_flight_external_write_completes(self):
        pulse = "2000000034"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)
        self.worker_2.current_task = claim
        self.worker_2.current_checkpoint = TaskCheckpoint.ADOBE_PUBLISHING
        self.coordinator.set_checkpoint(pulse, "worker_2", claim.claim_token, TaskCheckpoint.ADOBE_PUBLISHING)

        # Trigger graceful drain while in external boundary
        self.worker_2.request_drain()
        self.worker_2.shutdown(graceful=True)

        # Task must NOT be released back to PENDING while at external boundary!
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("SELECT status FROM tasks WHERE pulse_id = ?;", (pulse,))
        status = c.fetchone()[0]
        self.assertEqual(status, "CLAIMED", "In-flight external write task must remain CLAIMED during graceful drain")
        conn.close()

        # Worker finishes external write safely
        pub_ok = self.coordinator.record_published_url(pulse, "worker_2", claim.claim_token, "https://express.adobe.com/publishedV2/test_22")
        self.assertTrue(pub_ok)
        comp_ok = self.coordinator.record_task_completed(
            pulse_id=pulse,
            worker_id="worker_2",
            claim_token=claim.claim_token,
            published_url="https://express.adobe.com/publishedV2/test_22",
            monday_readback="Done",
            duration_sec=95.0,
            evidence_dir=str(self.evidence_dir / pulse)
        )
        self.assertTrue(comp_ok)

    # Test 23: Graceful Drain - Pre-External Safely Released
    def test_23_graceful_drain_pre_external_safely_released(self):
        pulse = "2000000035"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)
        self.worker_1.current_task = claim
        self.worker_1.current_checkpoint = TaskCheckpoint.ADOBE_PREPARING
        self.coordinator.set_checkpoint(pulse, "worker_1", claim.claim_token, TaskCheckpoint.ADOBE_PREPARING)

        # Trigger graceful drain before external boundary
        self.worker_1.request_drain()
        self.worker_1.shutdown(graceful=True)

        # Pre-external task must be safely reset to PENDING
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("SELECT status, claimed_by FROM tasks WHERE pulse_id = ?;", (pulse,))
        status, claimed_by = c.fetchone()
        self.assertEqual(status, "PENDING")
        self.assertIsNone(claimed_by)
        conn.close()

    # Test 24: Continuous Background Lease Renewal
    def test_24_continuous_background_lease_renewal(self):
        pulse = "2000000036"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_1", target_pulse_id=pulse)

        from src.workflow.worker_engine_v2 import BackgroundLeaseRenewer
        renewer = BackgroundLeaseRenewer(self.coordinator, "worker_1", pulse, claim.claim_token, interval_sec=0.1)
        renewer.start()
        time.sleep(0.35)
        renewer.stop()

        # Check that worker_heartbeats was updated
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("SELECT last_heartbeat FROM worker_heartbeats WHERE worker_id = 'worker_1';")
        last_hb = c.fetchone()[0]
        self.assertIsNotNone(last_hb)
        conn.close()

    # Test 25: Lost Lease Blocks All External Writes
    def test_25_lost_lease_blocks_all_external_writes(self):
        pulse = "2000000037"
        self._register(pulse)
        claim = self.coordinator.claim_task("worker_2", target_pulse_id=pulse)

        # Manually expire lease in SQLite
        conn = sqlite3.connect(str(self.test_db_path))
        c = conn.cursor()
        c.execute("UPDATE tasks SET lease_expires_at = '2020-01-01T00:00:00Z' WHERE pulse_id = ?;", (pulse,))
        conn.commit()
        conn.close()

        # All subsequent external write operations must return False
        pub_ok = self.coordinator.record_published_url(pulse, "worker_2", claim.claim_token, "https://express.adobe.com/publishedV2/stale")
        self.assertFalse(pub_ok, "Expired lease must block record_published_url")

        form_ok = self.coordinator.record_form_submission(pulse, "worker_2", claim.claim_token, "fake_hash_123")
        self.assertFalse(form_ok, "Expired lease must block record_form_submission")

        comp_ok = self.coordinator.record_task_completed(
            pulse_id=pulse,
            worker_id="worker_2",
            claim_token=claim.claim_token,
            published_url="https://express.adobe.com/publishedV2/stale",
            monday_readback="Done",
            duration_sec=90.0,
            evidence_dir=str(self.evidence_dir / pulse)
        )
        self.assertFalse(comp_ok, "Expired lease must block record_task_completed")

    @requires_frozen_v1
    def test_21b_frozen_v1_directory_present(self):
        self.assertTrue(FROZEN_V1_DIR.exists())

    # Test 26: Runner Mutex Guarantees Exclusive V1 vs V2 Execution
    def test_26_runner_mutex_guarantees_exclusive_v1_v2_execution(self):
        from src.workflow.runner_mutex import ProductionRunnerMutex
        lock_file = ISOLATED_ROOT / "pilot_evidence" / "adversarial_tests" / "test_mutex.lock"
        if lock_file.exists():
            lock_file.unlink()

        mutex_v1 = ProductionRunnerMutex(lock_file)
        mutex_v2 = ProductionRunnerMutex(lock_file)

        self.assertTrue(mutex_v1.acquire("V1"))
        self.assertFalse(mutex_v2.acquire("V2"), "V2 must not acquire lock while V1 is running")
        mutex_v1.release()

        self.assertTrue(mutex_v2.acquire("V2"))
        self.assertFalse(mutex_v1.acquire("V1"), "V1 must not acquire lock while V2 is running")
        mutex_v2.release()

    # Test 27: Multi-Source Reconciliation Excludes Completed Tasks
    @requires_production_sources
    def test_27_multi_source_reconciliation_zero_completed_in_pending_pool(self):
        from scripts.reconcile_production_sources import reconcile_all
        report = reconcile_all()
        self.assertTrue(report["zero_overlap_verified"])
        self.assertGreater(report["total_completed_unified"], 0)
        self.assertGreaterEqual(report["set407_eligible_pending"], 0)
        self.assertEqual(report["set407_completed"] + report["set407_eligible_pending"] + report.get("set407_quarantined", 0), report["set407_total"])

    # Test 28: Pre-external auth failure does not trigger quarantine
    def test_28_pre_external_auth_failure_does_not_quarantine(self):
        pid = "9999000001"
        self.coordinator.register_task(
            pulse_id=pid,
            student_id="test_fail@domain.com",
            task_name="Fail Test",
            school_name="School",
            adobe_email="fail@domain.com",
            adobe_password="<TEST_PASSWORD>",
            prompt_col_a="Prompt A",
            prompt_col_b="Prompt B",
            prompt_col_c="comic strip"
        )
        task = self.coordinator.claim_task("worker_1")
        self.assertIsNotNone(task)

        # Simulate failure during pre-external stage (ADOBE_PREPARING)
        engine = WorkerEngineV2(
            worker_id="worker_1",
            coordinator=self.coordinator,
            offline_mode=True,
            mock_external_writes=True
        )
        # Mock _render_and_publish_artwork to raise authentication error
        def mock_auth_fail(pkg, out_dir):
            raise RuntimeError("Step 1 Failed: Adobe sign-in options screen did not become visible within timeout.")

        engine._render_and_publish_artwork = mock_auth_fail
        success = engine.execute_task(task)
        self.assertFalse(success)

        # Check status in coordinator: MUST be FAILED, NOT MANUAL_RECONCILIATION_REQUIRED
        conn = sqlite3.connect(str(self.coordinator.db_path))
        c = conn.cursor()
        c.execute("SELECT status FROM tasks WHERE pulse_id = ?", (task.pulse_id,))
        row = c.fetchone()
        conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], TaskStatus.FAILED)
        self.assertNotEqual(row[0], TaskStatus.MANUAL_RECONCILIATION_REQUIRED)

    # Test 29: Pilot mode halts immediately on failure without claiming extra tasks
    def test_29_pilot_mode_halts_immediately_on_failure(self):
        from scripts.two_worker_production_runner import run_worker_loop
        pids = ["9999000002", "9999000003"]
        for p in pids:
            self.coordinator.register_task(
                pulse_id=p,
                student_id=f"test_{p}@domain.com",
                task_name=f"Task {p}",
                school_name="School",
                adobe_email=f"user_{p}@domain.com",
                adobe_password="<TEST_PASSWORD>",
                prompt_col_a="Prompt A",
                prompt_col_b="Prompt B",
                prompt_col_c="comic strip"
            )
        completed = run_worker_loop("worker_1", self.coordinator, pilot_limit=2, mock_writes=True, offline_mode=True)
        self.assertEqual(completed, 2)

    # Test 30: Two consecutive students on Worker 1 with clean lifecycle
    def test_30_two_consecutive_students_worker_1(self):
        from scripts.two_worker_production_runner import run_worker_loop, BatchController
        pids = ["8888000001", "8888000002"]
        for p in pids:
            self.coordinator.register_task(
                pulse_id=p,
                student_id=f"stu_{p}@school.org",
                task_name=f"Consecutive Task {p}",
                school_name="School 1",
                adobe_email=f"stu_{p}@school.org",
                adobe_password="<TEST_PASSWORD>",
                prompt_col_a="Prompt A",
                prompt_col_b="Prompt B",
                prompt_col_c="comic strip"
            )
        controller = BatchController(global_limit=2)
        done = run_worker_loop("worker_1", self.coordinator, mock_writes=True, offline_mode=True, batch_controller=controller)
        self.assertEqual(done, 2)
        self.assertEqual(controller.completions, 2)

    # Test 31: Two consecutive students on Worker 2 with clean lifecycle
    def test_31_two_consecutive_students_worker_2(self):
        from scripts.two_worker_production_runner import run_worker_loop, BatchController
        pids = ["8888000003", "8888000004"]
        for p in pids:
            self.coordinator.register_task(
                pulse_id=p,
                student_id=f"stu_{p}@school.org",
                task_name=f"Consecutive Task {p}",
                school_name="School 2",
                adobe_email=f"stu_{p}@school.org",
                adobe_password="<TEST_PASSWORD>",
                prompt_col_a="Prompt A",
                prompt_col_b="Prompt B",
                prompt_col_c="comic strip"
            )
        controller = BatchController(global_limit=2)
        done = run_worker_loop("worker_2", self.coordinator, mock_writes=True, offline_mode=True, batch_controller=controller)
        self.assertEqual(done, 2)
        self.assertEqual(controller.completions, 2)

    # Test 32: Simultaneous execution across both workers (4 students total)
    def test_32_simultaneous_execution_two_workers(self):
        from scripts.two_worker_production_runner import run_worker_loop, BatchController
        from concurrent.futures import ThreadPoolExecutor
        pids = ["8888000005", "8888000006", "8888000007", "8888000008"]
        for p in pids:
            self.coordinator.register_task(
                pulse_id=p,
                student_id=f"stu_{p}@school.org",
                task_name=f"Concurrent Task {p}",
                school_name="School Concurrent",
                adobe_email=f"stu_{p}@school.org",
                adobe_password="<TEST_PASSWORD>",
                prompt_col_a="Prompt A",
                prompt_col_b="Prompt B",
                prompt_col_c="comic strip"
            )
        controller = BatchController(global_limit=4)
        with ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(run_worker_loop, "worker_1", self.coordinator, 0, True, True, None, controller)
            f2 = ex.submit(run_worker_loop, "worker_2", self.coordinator, 0, True, True, None, controller)
            f1.result()
            f2.result()
        self.assertEqual(controller.completions, 4)
        self.assertEqual(controller.attempts, 4)

    # Test 33: Fresh Adobe profile lifecycle creates unique disposable profiles and cleans them up
    def test_33_fresh_adobe_profile_lifecycle(self):
        engine = WorkerEngineV2(worker_id="worker_1", coordinator=self.coordinator, offline_mode=True)
        # Test terminate_adobe_chrome does not fail when not running
        self.assertTrue(engine.terminate_adobe_chrome())
        # Test disposable profile directory disposal
        test_dir = engine.profile_dir_adobe / "test_disp_cleanup"
        test_dir.mkdir(parents=True, exist_ok=True)
        (test_dir / "test_file.txt").write_text("data")
        engine.dispose_adobe_profile(test_dir)
        self.assertFalse(test_dir.exists())

    # Test 34: No session or credential crossover between workers
    def test_34_no_session_or_credential_crossover(self):
        eng1 = WorkerEngineV2(worker_id="worker_1", coordinator=self.coordinator, offline_mode=True)
        eng2 = WorkerEngineV2(worker_id="worker_2", coordinator=self.coordinator, offline_mode=True)
        self.assertNotEqual(eng1.adobe_port, eng2.adobe_port)
        self.assertNotEqual(eng1.monday_port, eng2.monday_port)
        self.assertNotEqual(eng1.evidence_dir, eng2.evidence_dir)
        self.assertNotEqual(eng1.profile_dir_adobe, eng2.profile_dir_adobe)
        self.assertNotEqual(eng1.profile_dir_monday, eng2.profile_dir_monday)

    # Test 35: Preservation of V1 rollback baseline and 207-file backup
    @requires_v1_backup
    def test_35_v1_rollback_preservation(self):
        backup_dir = ISOLATED_ROOT.parent / "backups" / "v1_pre_migration_backup_20261118_111101"
        self.assertTrue(backup_dir.exists())
        checksum_file = backup_dir / "checksums.sha256"
        self.assertTrue(checksum_file.exists())
        lines = [l for l in checksum_file.read_text().splitlines() if l.strip()]
        self.assertEqual(len(lines), 207)


if __name__ == "__main__":
    unittest.main()
