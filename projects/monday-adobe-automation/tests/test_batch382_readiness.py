import unittest
import csv
import json
import re
import sqlite3
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conftest import HANDOVER_ROOT, requires_student_inventory

REPO_ROOT = Path(__file__).resolve().parent.parent

class TestBatch382Readiness(unittest.TestCase):
    def setUp(self):
        self.inventory_csv = HANDOVER_ROOT / "BATCH382_STUDENT_INVENTORY.csv"
        self.v2_db = REPO_ROOT / "data" / "v2_coordinator.db"
        self.prev_tasks_json = HANDOVER_ROOT / "LukeZigger-Adobe-Agent-Overnight-WorkingCopy" / "pilot_evidence" / "discovered_monday_tasks.json"

    @requires_student_inventory
    def test_01_batch382_inventory_count_and_schema(self):
        self.assertTrue(self.inventory_csv.exists(), "BATCH382_STUDENT_INVENTORY.csv must exist")
        with open(self.inventory_csv, "r", encoding="utf-8") as f:
            reader = list(csv.DictReader(f))
        
        self.assertEqual(len(reader), 200, "Batch 382 inventory must contain exactly 200 student tasks")
        
        expected_cols = {"row_index", "pulse_id", "task_name", "school_name", "adobe_email", "has_password", "url_status", "region", "spoc_group"}
        self.assertTrue(expected_cols.issubset(set(reader[0].keys())), f"Missing expected columns in inventory: {expected_cols - set(reader[0].keys())}")

    @requires_student_inventory
    def test_02_zero_overlap_with_previous_batches(self):
        with open(self.inventory_csv, "r", encoding="utf-8") as f:
            b382_rows = list(csv.DictReader(f))
        
        b382_pids = set(r["pulse_id"] for r in b382_rows if r["pulse_id"])
        b382_emails = set(r["adobe_email"].lower() for r in b382_rows if r["adobe_email"])
        
        # Check against SET 407 in V2 DB
        if self.v2_db.exists():
            conn = sqlite3.connect(str(self.v2_db))
            c = conn.cursor()
            c.execute("SELECT pulse_id, adobe_email FROM tasks")
            v2_tasks = c.fetchall()
            conn.close()
            
            v2_pids = set(r[0] for r in v2_tasks)
            v2_emails = set((r[1] or "").lower() for r in v2_tasks if r[1])
            
            overlap_pids = b382_pids.intersection(v2_pids)
            overlap_emails = b382_emails.intersection(v2_emails)
            
            self.assertEqual(len(overlap_pids), 0, f"Found unexpected pulse_id overlap with V2: {overlap_pids}")
            self.assertEqual(len(overlap_emails), 0, f"Found unexpected email overlap with V2: {overlap_emails}")

        # Check against previous discovered tasks (SET 247 + SET 407)
        if self.prev_tasks_json.exists():
            with open(self.prev_tasks_json, "r", encoding="utf-8") as f:
                prev_data = json.load(f)
            prev_pids = set(prev_data.keys())
            prev_emails = set(v.get("adobe_email", "").lower() for v in prev_data.values() if v.get("adobe_email"))
            
            overlap_prev_pids = b382_pids.intersection(prev_pids)
            overlap_prev_emails = b382_emails.intersection(prev_emails)
            
            self.assertEqual(len(overlap_prev_pids), 0, f"Found unexpected pulse_id overlap with previous batches: {overlap_prev_pids}")
            self.assertEqual(len(overlap_prev_emails), 0, f"Found unexpected email overlap with previous batches: {overlap_prev_emails}")

    @requires_student_inventory
    def test_03_batch382_group_normalization(self):
        target_group = "SET 382"
        target_clean = " ".join(target_group.casefold().split())
        self.assertEqual(target_clean, "set 382")
        
        # Verify normalization matches group values in inventory
        with open(self.inventory_csv, "r", encoding="utf-8") as f:
            b382_rows = list(csv.DictReader(f))
        
        for r in b382_rows:
            group_clean = " ".join((r.get("spoc_group") or "").casefold().split())
            self.assertEqual(group_clean, target_clean, f"Invalid group in row: {r.get('spoc_group')}")

    def test_04_batch382_duplicate_prevention_logic(self):
        import tempfile
        import shutil
        from src.workflow.task_coordinator_v2 import TaskCoordinatorV2
        
        temp_dir = Path(tempfile.mkdtemp(prefix="lz_b382_test_"))
        try:
            coord = TaskCoordinatorV2(root_dir=temp_dir, db_name="test_b382_coord.db")
            # Register a task
            coord.register_task(
                pulse_id="3820000001",
                student_id="b382_stud@school.in",
                task_name="Student – Test School",
                school_name="Test School",
                adobe_email="b382_stud@school.in",
                adobe_password="<TEST_PASSWORD>",
                prompt_col_a="Prompt A",
                prompt_col_b="Prompt B",
                prompt_col_c="Prompt C"
            )
            
            # Record published link in coordinator DB
            conn = sqlite3.connect(coord.db_path)
            c = conn.cursor()
            c.execute("UPDATE tasks SET published_url = ? WHERE pulse_id = ?", 
                      ("https://express.adobe.com/publishedV2/urn:aaid:sc:AP:test382link", "3820000001"))
            conn.commit()
            conn.close()
            
            # Verify duplicate detection via external state
            ext = coord.get_external_state("3820000001")
            self.assertTrue(ext["has_published_url"], "Must recognize existing published link")
            self.assertEqual(ext["published_url"], "https://express.adobe.com/publishedV2/urn:aaid:sc:AP:test382link")
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
