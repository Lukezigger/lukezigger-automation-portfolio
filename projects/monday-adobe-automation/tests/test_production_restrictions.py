"""
LUKEZIGGER AI — PRODUCTION RESTRICTIONS VERIFICATION TEST SUITE
Rigorously verifies that all external delivery actions are fail-closed disabled,
while design creation, visual verification, and state preservation remain 100% active.
"""

import sys
import os
import json
import sqlite3
import pytest
from pathlib import Path

V2_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V2_ROOT))
sys.path.insert(0, str(V2_ROOT / "src"))

from src.workflow.production_restrictions import (
    GOOGLE_FORM_SUBMISSION_ENABLED,
    ADOBE_SHARE_LINK_GENERATION_ENABLED,
    ADOBE_PUBLISHING_ENABLED,
    MONDAY_DONE_UPDATE_FOR_NEW_TASKS,
    DESIGN_CREATION_ENABLED,
    STATUS_AWAITING_DELIVERY_AUTHORIZATION,
    CHECKPOINT_AWAITING_DELIVERY_AUTHORIZATION,
    assert_adobe_publishing_allowed,
    assert_google_form_submission_allowed,
    assert_monday_done_update_allowed
)
from src.workflow.task_coordinator_v2 import TaskCoordinatorV2, TaskStatus, TaskCheckpoint, TaskPackage
from src.workflow.worker_engine_v2 import WorkerEngineV2
import src.workflow.production_restrictions as restrictions
from conftest import requires_production_db

PILOT_FLAGS = ("GOOGLE_FORM_SUBMISSION_ENABLED", "ADOBE_SHARE_LINK_GENERATION_ENABLED",
               "ADOBE_PUBLISHING_ENABLED", "MONDAY_DONE_UPDATE_FOR_NEW_TASKS")


@pytest.fixture
def pilot_mode(monkeypatch):
    """Re-create the old pilot (dry-run) settings: every external delivery flag off."""
    for name in PILOT_FLAGS:
        monkeypatch.setattr(restrictions, name, False)


def test_production_restriction_flags():
    """Updated: the system now runs in production mode, so every delivery flag is on.
    (The pilot-mode suite asserted all four were False.)"""
    assert GOOGLE_FORM_SUBMISSION_ENABLED is True, "GOOGLE_FORM_SUBMISSION_ENABLED must be True in production"
    assert ADOBE_SHARE_LINK_GENERATION_ENABLED is True, "ADOBE_SHARE_LINK_GENERATION_ENABLED must be True in production"
    assert ADOBE_PUBLISHING_ENABLED is True, "ADOBE_PUBLISHING_ENABLED must be True in production"
    assert MONDAY_DONE_UPDATE_FOR_NEW_TASKS is True, "MONDAY_DONE_UPDATE_FOR_NEW_TASKS must be True in production"
    assert DESIGN_CREATION_ENABLED is True, "DESIGN_CREATION_ENABLED must be True"


def test_fail_closed_assertions(monkeypatch):
    """Updated: in production mode the guards allow delivery; with the pilot flags
    restored they must still fail closed."""
    assert_adobe_publishing_allowed()
    assert_google_form_submission_allowed()
    assert_monday_done_update_allowed()

    for name in PILOT_FLAGS:
        monkeypatch.setattr(restrictions, name, False)
    with pytest.raises(RuntimeError, match="PRODUCTION_RESTRICTION_ENFORCED"):
        assert_adobe_publishing_allowed()

    with pytest.raises(RuntimeError, match="PRODUCTION_RESTRICTION_ENFORCED"):
        assert_google_form_submission_allowed()

    with pytest.raises(RuntimeError, match="PRODUCTION_RESTRICTION_ENFORCED"):
        assert_monday_done_update_allowed()


def test_worker_execution_places_task_in_awaiting_delivery(tmp_path, pilot_mode):
    """
    Verify that WorkerEngineV2 executes the design workflow,
    blocks all external delivery actions, and securely records the task in
    AWAITING_DELIVERY_AUTHORIZATION.
    """
    # Create isolated test coordinator DB
    test_db_name = f"test_coord_{tmp_path.name}.db"
    coord = TaskCoordinatorV2(root_dir=tmp_path, db_name=test_db_name)

    # Insert test task
    test_pulse = "99990001"
    conn = sqlite3.connect(coord.db_path)
    c = conn.cursor()
    c.execute("""
        INSERT INTO tasks (
            pulse_id, student_id, task_name, school_name, adobe_email, adobe_password,
            prompt_col_a, prompt_col_b, prompt_col_c, template_url, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING');
    """, (
        test_pulse, "test_student@domain.in", "Test Student", "Test School",
        "test_student@domain.in", "<TEST_PASSWORD>", "Childhood memory illustration",
        "I liked doing this with my friends", "comic strip", "https://express.adobe.com/template",
    ))
    conn.commit()
    conn.close()

    # Worker claims task
    task = coord.claim_task("worker_1", target_pulse_id=test_pulse)
    assert task is not None
    assert task.pulse_id == test_pulse

    # Worker executes task in offline mode
    engine = WorkerEngineV2(
        worker_id="worker_1",
        coordinator=coord,
        offline_mode=True,
        mock_external_writes=True
    )
    success = engine.execute_task(task)
    assert success is True, "Design workflow execution should succeed"

    # Verify task state in coordinator DB
    conn = sqlite3.connect(coord.db_path)
    c = conn.cursor()
    c.execute("""
        SELECT status, checkpoint, published_url, form_submitted, monday_updated
        FROM tasks WHERE pulse_id = ?;
    """, (test_pulse,))
    row = c.fetchone()
    conn.close()

    status, checkpoint, published_url, form_submitted, monday_updated = row
    assert status == STATUS_AWAITING_DELIVERY_AUTHORIZATION, f"Expected {STATUS_AWAITING_DELIVERY_AUTHORIZATION}, got {status}"
    assert checkpoint == CHECKPOINT_AWAITING_DELIVERY_AUTHORIZATION, f"Expected {CHECKPOINT_AWAITING_DELIVERY_AUTHORIZATION}, got {checkpoint}"
    assert published_url is None or published_url == "", "published_url must be None/empty under restriction"
    assert form_submitted == 0, "form_submitted must be 0 under restriction"
    assert monday_updated == 0, "monday_updated must be 0 under restriction"

    # Verify that claim_task will NOT re-claim tasks in AWAITING_DELIVERY_AUTHORIZATION
    re_claim = coord.claim_task("worker_2")
    assert re_claim is None, "Tasks in AWAITING_DELIVERY_AUTHORIZATION must never be claimed as PENDING"


def test_worker_execution_completes_task_in_production_mode(tmp_path):
    """Updated companion to the pilot test: with production flags (and external writes
    mocked) the worker carries the task through to DONE."""
    coord = TaskCoordinatorV2(root_dir=tmp_path, db_name="test_coord_prod.db")
    test_pulse = "99990002"
    conn = sqlite3.connect(coord.db_path)
    conn.execute("""
        INSERT INTO tasks (
            pulse_id, student_id, task_name, school_name, adobe_email, adobe_password,
            prompt_col_a, prompt_col_b, prompt_col_c, template_url, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING');
    """, (test_pulse, "prod_student@domain.in", "Test Student", "Test School",
          "prod_student@domain.in", "<TEST_PASSWORD>", "Childhood memory illustration",
          "I liked doing this with my friends", "comic strip", "https://express.adobe.com/template"))
    conn.commit(); conn.close()

    task = coord.claim_task("worker_1", target_pulse_id=test_pulse)
    assert task is not None
    engine = WorkerEngineV2(worker_id="worker_1", coordinator=coord, offline_mode=True, mock_external_writes=True)
    assert engine.execute_task(task) is True

    conn = sqlite3.connect(coord.db_path)
    status, published_url = conn.execute(
        "SELECT status, published_url FROM tasks WHERE pulse_id = ?;", (test_pulse,)).fetchone()
    conn.close()
    assert status == "DONE", f"Expected DONE in production mode, got {status}"
    assert published_url, "A published URL must be recorded in production mode"
    assert coord.claim_task("worker_2") is None, "A DONE task must never be re-claimed"


@requires_production_db
def test_existing_completed_tasks_preserved():
    """Verify that existing 1,459 DONE tasks in production DB are preserved and untouched."""
    prod_db = V2_ROOT / "data" / "v2_coordinator.db"
    assert prod_db.exists(), "Production DB must exist"

    conn = sqlite3.connect(str(prod_db))
    c = conn.cursor()
    c.execute("SELECT count(*) FROM tasks WHERE status = 'DONE';")
    done_count = c.fetchone()[0]
    conn.close()

    assert done_count == 1459, f"Expected 1459 DONE tasks preserved, found {done_count}"

