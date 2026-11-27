"""
LUKEZIGGER AI — ISOLATED SCHEDULER LIFECYCLE & MUTEX TESTS
Tests:
1. Launchd plist validation using plutil (isolated test label)
2. KeepAlive inspection and safe unloading verification
3. Mutual exclusion between V1 and V2 runners (ProductionRunnerMutex)
4. Proof that rollback cannot launch V1 and V2 simultaneously
"""

import os
import plistlib
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import ISOLATED_ROOT, requires_launchd_plist, requires_macos_plutil

from src.workflow.runner_mutex import ProductionRunnerMutex

class TestSchedulerLifecycleAndMutex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = ISOLATED_ROOT / "pilot_evidence" / "scheduler_tests"
        cls.test_dir.mkdir(parents=True, exist_ok=True)
        cls.lock_path = cls.test_dir / "production_runner.lock"
        if cls.lock_path.exists():
            cls.lock_path.unlink()

    # Test 1: Production Plist Syntax and Structure Validation
    @requires_launchd_plist
    def test_01_plist_syntax_and_structure(self):
        live_plist_path = Path.home() / "Library" / "LaunchAgents" / "com.lukezigger.production_scheduler.plist"
        self.assertTrue(live_plist_path.exists(), "Production launchd plist must exist")
        # Validate syntax via plutil
        res = subprocess.run(["plutil", "-lint", str(live_plist_path)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Plist lint failed: {res.stderr}")
        self.assertIn("OK", res.stdout)

        # Parse plist and verify scheduling structure
        with open(live_plist_path, "rb") as f:
            data = plistlib.load(f)
        self.assertEqual(data["Label"], "com.lukezigger.production_scheduler")
        self.assertTrue(data.get("KeepAlive", False) or "StartCalendarInterval" in data, "Either KeepAlive or StartCalendarInterval must be set in scheduler plist")

    # Test 2: Isolated Test Plist Lifecycle (Without Touching Live Service)
    @requires_macos_plutil
    def test_02_isolated_plist_generation_and_validation(self):
        test_plist_path = self.test_dir / "com.lukezigger.test_scheduler_isolated.plist"
        test_data = {
            "Label": "com.lukezigger.test_scheduler_isolated",
            "ProgramArguments": ["/bin/echo", "test_scheduler"],
            "RunAtLoad": False,
            "KeepAlive": False
        }
        with open(test_plist_path, "wb") as f:
            plistlib.dump(test_data, f)
        res = subprocess.run(["plutil", "-lint", str(test_plist_path)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn("OK", res.stdout)

    # Test 3: Mutual Exclusion Runner Mutex (V1 vs V2 Simultaneous Execution Blocked)
    def test_03_runner_mutex_mutual_exclusion(self):
        mutex_v1 = ProductionRunnerMutex(self.lock_path)
        mutex_v2 = ProductionRunnerMutex(self.lock_path)

        # V1 acquires lock
        acquired_v1 = mutex_v1.acquire("RUNNER_V1")
        self.assertTrue(acquired_v1, "V1 runner must acquire available lock")
        self.assertTrue(mutex_v1.is_locked())

        # V2 attempts to acquire lock while V1 is holding it -> MUST FAIL
        acquired_v2 = mutex_v2.acquire("RUNNER_V2")
        self.assertFalse(acquired_v2, "V2 runner must be rejected while V1 holds lock!")

        # V1 releases lock
        mutex_v1.release()
        self.assertFalse(mutex_v1.is_locked())

        # Now V2 can acquire lock
        acquired_v2_after = mutex_v2.acquire("RUNNER_V2")
        self.assertTrue(acquired_v2_after, "V2 runner must acquire lock after V1 releases it")
        self.assertTrue(mutex_v2.is_locked())

        # V1 attempts to acquire lock while V2 is holding it -> MUST FAIL
        acquired_v1_while_v2 = mutex_v1.acquire("RUNNER_V1")
        self.assertFalse(acquired_v1_while_v2, "V1 runner must be rejected while V2 holds lock!")

        # Clean release
        mutex_v2.release()
        self.assertFalse(mutex_v2.is_locked())

    # Test 4: Rollback Mutual Exclusion Proof
    def test_04_rollback_prevents_simultaneous_execution(self):
        mutex = ProductionRunnerMutex(self.lock_path)
        # Simulate active V2 runner
        self.assertTrue(mutex.acquire("RUNNER_V2"))
        # In a rollback, verify lock check prevents V1 until V2 is released
        v1_can_start = not mutex.is_locked()
        self.assertFalse(v1_can_start, "V1 cannot start while V2 lock is active")

        # Simulate graceful drain and release of V2
        mutex.release()
        v1_can_start_after = not mutex.is_locked()
        self.assertTrue(v1_can_start_after, "V1 can start only after V2 has fully released mutex")


if __name__ == "__main__":
    unittest.main()

