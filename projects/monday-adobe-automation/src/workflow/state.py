"""Durable per-task step ledger and reconciliation audit system (R12).

* A step is recorded only after its postcondition was observed, with evidence.
* Before any external write that cannot be safely repeated (credit spend,
  publish, form submit, monday.com write, document creation) a *pending* marker
  is written first. If the process dies, the marker is still there on resume
  and the task stops as UNCERTAIN instead of repeating the write.
* Clearing an UNCERTAIN state requires an authorized reviewer, documented
  authorization basis, explicit decision, and verifiable evidence reference,
  which is persisted to an append-only reconciliation audit log.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import UncertainExternalWrite

STEPS = [
    "TASK_IDENTIFIED",
    "ADOBE_AUTHENTICATED",
    "DOCUMENT_BOUND",
    "IMAGE_APPLIED",        # includes PROMPT_VERIFIED as its first check
    "TEXT_VERIFIED",
    "FONT_VERIFIED",
    "BACKGROUND_VERIFIED",
    "LAYERS_VERIFIED",      # camera + sticker removed, yellow circle kept
    "ASSET_VERIFIED",
    "DESIGN_VERIFIED",
    "PUBLISHED_VERIFIED",
    "FORM_CONFIRMED",
    "MONDAY_CONFIRMED",
    "DONE",
]
PENDING_KINDS = ("DOCUMENT", "GENERATION", "PUBLISH", "FORM", "MONDAY")

KIND_TO_STEP = {
    "DOCUMENT": "DOCUMENT_BOUND",
    "GENERATION": "IMAGE_APPLIED",
    "PUBLISH": "PUBLISHED_VERIFIED",
    "FORM": "FORM_CONFIRMED",
    "MONDAY": "MONDAY_CONFIRMED",
}

AUTHORIZED_RECONCILERS = {
    "lead_qa_reviewer",
    "systems_supervisor",
    "compliance_auditor",
    "independent_claude_auditor",
    "security_review_officer",
}

RECONCILIATION_DECISIONS = {
    "CONFIRMED_COMMITTED",    # The write happened and was externally verified; records step
    "CONFIRMED_FAILED",       # The write did not happen; task aborted / reset safely
    "PERMANENTLY_QUARANTINED",# Task cannot proceed and is permanently locked
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


class StepStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS workflow_steps (
                task_id TEXT NOT NULL, step TEXT NOT NULL, evidence TEXT NOT NULL,
                recorded_at TEXT NOT NULL, PRIMARY KEY (task_id, step))""")
            c.execute("""CREATE TABLE IF NOT EXISTS workflow_pending (
                task_id TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL,
                started_at TEXT NOT NULL, PRIMARY KEY (task_id, kind))""")
            c.execute("""CREATE TABLE IF NOT EXISTS workflow_uncertain (
                task_id TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL,
                recorded_at TEXT NOT NULL, PRIMARY KEY (task_id, kind))""")
            c.execute("""CREATE TABLE IF NOT EXISTS workflow_reconciliation (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                reviewer_id TEXT NOT NULL,
                authorization_basis TEXT NOT NULL,
                decision TEXT NOT NULL,
                evidence_ref TEXT NOT NULL,
                evidence_sha256 TEXT NOT NULL DEFAULT '',
                rationale TEXT NOT NULL,
                reconciled_at TEXT NOT NULL
            )""")
            cols = {row[1] for row in c.execute("PRAGMA table_info(workflow_reconciliation)").fetchall()}
            if "evidence_sha256" not in cols:
                c.execute("ALTER TABLE workflow_reconciliation ADD COLUMN evidence_sha256 TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            yield c
        finally:
            c.close()

    # -- steps ------------------------------------------------------------
    def done(self, task_id: str, step: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM workflow_steps WHERE task_id=? AND step=?",
                             (task_id, step)).fetchone() is not None

    def evidence(self, task_id: str, step: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT evidence FROM workflow_steps WHERE task_id=? AND step=?",
                            (task_id, step)).fetchone()
        return json.loads(row[0]) if row else None

    def record(self, task_id: str, step: str, evidence: dict[str, Any]) -> None:
        if step not in STEPS:
            raise ValueError(f"unknown step {step}")
        idx = STEPS.index(step)
        missing = [s for s in STEPS[:idx] if not self.done(task_id, s)]
        if missing:
            raise ValueError(f"cannot record {step}; earlier steps missing: {missing}")
        if not evidence:
            raise ValueError("a step needs evidence")
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO workflow_steps VALUES (?,?,?,?)",
                      (task_id, step, json.dumps(evidence, sort_keys=True), _now()))

    def completed(self, task_id: str) -> list[str]:
        return [s for s in STEPS if self.done(task_id, s)]

    # -- pending external writes -----------------------------------------
    def begin_external(self, task_id: str, kind: str, detail: dict) -> None:
        assert kind in PENDING_KINDS
        self.assert_no_uncertainty(task_id)
        with self._conn() as c:
            c.execute("INSERT INTO workflow_pending VALUES (?,?,?,?)",
                      (task_id, kind, json.dumps(detail, sort_keys=True), _now()))

    def update_pending(self, task_id: str, kind: str, detail: dict) -> None:
        """Update intermediate progress details for an active external write."""
        assert kind in PENDING_KINDS
        with self._conn() as c:
            c.execute("UPDATE workflow_pending SET detail=? WHERE task_id=? AND kind=?",
                      (json.dumps(detail, sort_keys=True), task_id, kind))

    def get_pending(self, task_id: str, kind: str) -> dict | None:
        """Retrieve active pending write detail if any."""
        with self._conn() as c:
            row = c.execute("SELECT detail FROM workflow_pending WHERE task_id=? AND kind=?",
                            (task_id, kind)).fetchone()
        return json.loads(row[0]) if row else None

    def end_external(self, task_id: str, kind: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM workflow_pending WHERE task_id=? AND kind=?", (task_id, kind))

    def mark_uncertain(self, task_id: str, kind: str, detail: dict) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO workflow_uncertain VALUES (?,?,?,?)",
                      (task_id, kind, json.dumps(detail, sort_keys=True), _now()))
            c.execute("DELETE FROM workflow_pending WHERE task_id=? AND kind=?", (task_id, kind))

    def uncertain(self, task_id: str) -> dict[str, dict]:
        with self._conn() as c:
            rows = c.execute("SELECT kind, detail FROM workflow_uncertain WHERE task_id=?",
                             (task_id,)).fetchall()
        return {k: json.loads(d) for k, d in rows}

    def assert_no_uncertainty(self, task_id: str) -> None:
        """Stop if a previous run left an unfinished or uncertain external write."""
        with self._conn() as c:
            pend = c.execute("SELECT kind, detail FROM workflow_pending WHERE task_id=?",
                             (task_id,)).fetchall()
        for kind, detail in pend:
            # A write that was started but never confirmed or rolled back is uncertain.
            self.mark_uncertain(task_id, kind, {"reason": "process stopped mid-write",
                                                "detail": json.loads(detail)})
        unc = self.uncertain(task_id)
        if unc:
            for k, d in unc.items():
                if isinstance(d, dict) and d.get("quarantined"):
                    raise UncertainExternalWrite(k, "permanently quarantined; task locked", unc)
            kind = sorted(unc)[0]
            raise UncertainExternalWrite(kind, "manual reconciliation required", unc)

    # -- audited reconciliation (Finding F-05) ----------------------------
    def reconcile_uncertain(
        self,
        task_id: str,
        kind: str,
        *,
        reviewer_id: str,
        authorization_basis: str,
        decision: str,
        evidence_ref: str,
        rationale: str,
        step_evidence: dict | None = None,
    ) -> dict[str, Any]:
        """Reconcile an uncertain external write with authorization check and append-only audit trail."""
        if kind not in PENDING_KINDS:
            raise ValueError(f"unknown external write kind: {kind}")

        unc = self.uncertain(task_id)
        if kind not in unc:
            raise ValueError(f"task {task_id} has no uncertain state for {kind}")

        if not reviewer_id or reviewer_id not in AUTHORIZED_RECONCILERS:
            raise PermissionError(f"unauthorized reconciler: {reviewer_id!r}")

        if not authorization_basis or len(authorization_basis.strip()) < 3:
            raise ValueError("authorization basis required (e.g. ticket number, incident reference)")

        if decision not in RECONCILIATION_DECISIONS:
            raise ValueError(f"invalid reconciliation decision: {decision!r}")

        if not evidence_ref or not evidence_ref.strip():
            raise ValueError("evidence reference is required")

        # Every reconciliation requires an existing, non-empty local evidence file
        # whose SHA-256 digest is permanently recorded in the audit ledger (no URL/URN bypass).
        ev_p = Path(evidence_ref.strip())
        if not ev_p.is_file() or ev_p.stat().st_size == 0:
            raise ValueError(f"evidence file does not exist or is empty: {evidence_ref}")
        ev_sha256 = _sha256_file(ev_p)

        if not rationale or len(rationale.strip()) < 10:
            raise ValueError("detailed rationale required (minimum 10 characters)")

        now = _now()

        # If decision is CONFIRMED_COMMITTED, the external write was verified.
        # Record the step evidence so resume never re-executes the write!
        if decision == "CONFIRMED_COMMITTED":
            step = KIND_TO_STEP.get(kind)
            if not step:
                raise ValueError(f"no step mapping for {kind}")
            if not step_evidence:
                raise ValueError(f"step_evidence dictionary required for decision {decision}")
            self.record(
                task_id,
                step,
                {
                    **step_evidence,
                    "reconciled_by": reviewer_id,
                    "reconciled_at": now,
                    "evidence_sha256": ev_sha256,
                },
            )

        # Insert immutable audit record
        with self._conn() as c:
            c.execute(
                """INSERT INTO workflow_reconciliation
                   (task_id, kind, reviewer_id, authorization_basis, decision, evidence_ref, evidence_sha256, rationale, reconciled_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    kind,
                    reviewer_id,
                    authorization_basis.strip(),
                    decision,
                    evidence_ref.strip(),
                    ev_sha256,
                    rationale.strip(),
                    now,
                ),
            )
            c.execute("DELETE FROM workflow_pending WHERE task_id=? AND kind=?", (task_id, kind))
            if decision == "PERMANENTLY_QUARANTINED":
                quarantine_detail = {
                    "quarantined": True,
                    "reason": "permanently quarantined via audited reconciliation",
                    "reviewer_id": reviewer_id,
                    "authorization_basis": authorization_basis.strip(),
                    "evidence_sha256": ev_sha256,
                    "reconciled_at": now,
                }
                c.execute(
                    "INSERT OR REPLACE INTO workflow_uncertain VALUES (?,?,?,?)",
                    (task_id, kind, json.dumps(quarantine_detail, sort_keys=True), now),
                )
            else:
                c.execute("DELETE FROM workflow_uncertain WHERE task_id=? AND kind=?", (task_id, kind))

        return {
            "task_id": task_id,
            "kind": kind,
            "reviewer_id": reviewer_id,
            "decision": decision,
            "evidence_sha256": ev_sha256,
            "reconciled_at": now,
        }

    def clear_uncertain(self, task_id: str, kind: str, reviewer: str) -> None:
        """Deprecated: delegates to reconcile_uncertain with safety checks."""
        raise RuntimeError(
            "clear_uncertain() is disabled for safety. Use reconcile_uncertain() with documented "
            "authorization_basis, decision, evidence_ref, and rationale."
        )

    def reconciliations(self, task_id: str) -> list[dict[str, Any]]:
        """Retrieve audit trail of reconciliation actions for a task."""
        with self._conn() as c:
            rows = c.execute(
                """SELECT id, task_id, kind, reviewer_id, authorization_basis, decision,
                          evidence_ref, evidence_sha256, rationale, reconciled_at
                   FROM workflow_reconciliation WHERE task_id=? ORDER BY id ASC""",
                (task_id,),
            ).fetchall()
        return [
            {
                "id": r[0],
                "task_id": r[1],
                "kind": r[2],
                "reviewer_id": r[3],
                "authorization_basis": r[4],
                "decision": r[5],
                "evidence_ref": r[6],
                "evidence_sha256": r[7],
                "rationale": r[8],
                "reconciled_at": r[9],
            }
            for r in rows
        ]
