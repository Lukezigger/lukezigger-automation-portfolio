"""Database management and SQLite state tracking for LukeZigger Adobe Automation Agent."""

import sqlite3
from datetime import datetime, timezone, date
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple


class DatabaseManager:
    """Manages SQLite storage for prompts, tasks, retry states, and metrics."""

    def __init__(self, db_path: str = "./data/agent_tasks.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def _now(self) -> str:
        """Return ISO timestamp in UTC."""
        return datetime.now(timezone.utc).isoformat()

    def _connect(self) -> sqlite3.Connection:
        """Create a connection with row factory enabled."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_db(self) -> None:
        """Initialize SQLite database schema."""
        conn = self._connect()
        try:
            with conn:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS prompts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        sheet_name TEXT NOT NULL,
                        row_index INTEGER NOT NULL,
                        image_prompt TEXT NOT NULL,
                        message_text TEXT NOT NULL,
                        icon_keyword TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'AVAILABLE',  -- 'AVAILABLE', 'RESERVED', 'USED'
                        assigned_task_id TEXT,
                        used_at TIMESTAMP,
                        UNIQUE(sheet_name, row_index)
                    );

                    CREATE INDEX IF NOT EXISTS idx_prompts_status ON prompts(status);
                    CREATE INDEX IF NOT EXISTS idx_prompts_task ON prompts(assigned_task_id);

                    CREATE TABLE IF NOT EXISTS tasks (
                        monday_task_id TEXT PRIMARY KEY,
                        task_name TEXT,
                        school_name TEXT,
                        spoc_group TEXT,
                        adobe_email TEXT,
                        prompt_id INTEGER,
                        status TEXT NOT NULL DEFAULT 'PENDING', 
                        -- Statuses: 'PENDING', 'ASSIGNED', 'ADOBE_COMPLETED', 'FORM_COMPLETED', 'DONE', 'FAILED', 'PAUSED'
                        generated_link TEXT,
                        form_submitted INTEGER NOT NULL DEFAULT 0,
                        monday_updated INTEGER NOT NULL DEFAULT 0,
                        error_message TEXT,
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        created_at TIMESTAMP NOT NULL,
                        updated_at TIMESTAMP NOT NULL,
                        completed_at TIMESTAMP,
                        FOREIGN KEY (prompt_id) REFERENCES prompts(id) ON DELETE SET NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
                    CREATE INDEX IF NOT EXISTS idx_tasks_adobe_email ON tasks(adobe_email);

                    CREATE TABLE IF NOT EXISTS daily_metrics (
                        metric_date TEXT PRIMARY KEY,
                        target_count INTEGER NOT NULL DEFAULT 220,
                        completed_count INTEGER NOT NULL DEFAULT 0,
                        failed_count INTEGER NOT NULL DEFAULT 0,
                        created_at TIMESTAMP NOT NULL,
                        updated_at TIMESTAMP NOT NULL
                    );
                """)
            with conn:
                conn.execute("""CREATE TABLE IF NOT EXISTS student_documents (
                    monday_task_id TEXT PRIMARY KEY REFERENCES tasks(monday_task_id),
                    adobe_email TEXT NOT NULL,
                    document_id TEXT NOT NULL UNIQUE,
                    document_url TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )""")
        finally:
            conn.close()

    # --- Durable per-student Adobe document ownership ---

    def get_student_document(self, monday_task_id: str) -> Optional[Dict[str, Any]]:
        """Return a previously bound document; never infer ownership from an editor URL."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM student_documents WHERE monday_task_id = ?", (monday_task_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def bind_student_document(self, monday_task_id: str, adobe_email: str,
                              document_id: str, document_url: str) -> Dict[str, Any]:
        """Atomically bind one task/account to one unique saved AP document.

        Existing bindings are immutable. A different task cannot claim the same
        document. This does NOT prove Adobe account ownership; the browser must
        independently verify access before making any edits.
        """
        import re
        from urllib.parse import urlparse
        uuid = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
        adobe_email = (adobe_email or "").strip().lower()
        document_id = (document_id or "").strip().lower()
        parsed = urlparse(document_url or "")
        if not monday_task_id or not adobe_email or not re.fullmatch(uuid, document_id, re.I):
            raise ValueError("Invalid task, account or Adobe document identity")
        if (parsed.scheme != "https" or parsed.hostname != "express.adobe.com" or
            not re.fullmatch(r"/id/urn:aaid:sc:AP:" + uuid + r"/?", parsed.path, re.I) or
            parsed.path.lower().rstrip('/').split(':')[-1] != document_id):
            raise ValueError("Document must be a saved Adobe AP editor URL matching its ID")
        now = self._now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT adobe_email FROM tasks WHERE monday_task_id = ?", (monday_task_id,)).fetchone()
            if task is None or (task['adobe_email'] or '').strip().lower() != adobe_email:
                raise ValueError("Task account mismatch or unknown task")
            previous = conn.execute("SELECT * FROM student_documents WHERE monday_task_id = ?", (monday_task_id,)).fetchone()
            if previous:
                if previous['document_id'] != document_id or previous['adobe_email'] != adobe_email:
                    raise ValueError("Task already bound to another document/account")
                conn.commit()
                return dict(previous)
            conn.execute("""INSERT INTO student_documents
                (monday_task_id, adobe_email, document_id, document_url, created_at)
                VALUES (?, ?, ?, ?, ?)""", (monday_task_id, adobe_email, document_id, document_url, now))
            conn.commit()
            return dict(conn.execute("SELECT * FROM student_documents WHERE monday_task_id = ?", (monday_task_id,)).fetchone())
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise ValueError("Document is already assigned to a different student") from exc
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # --- Prompt Operations ---

    def insert_prompts(self, prompt_list: List[Dict[str, Any]]) -> int:
        """Bulk insert prompts if not already present. Returns number of inserted rows."""
        inserted = 0
        conn = self._connect()
        try:
            with conn:
                cursor = conn.cursor()
                for p in prompt_list:
                    try:
                        cursor.execute("""
                            INSERT OR IGNORE INTO prompts (sheet_name, row_index, image_prompt, message_text, icon_keyword, status)
                            VALUES (?, ?, ?, ?, ?, 'AVAILABLE')
                        """, (
                            p["sheet_name"],
                            p["row_index"],
                            p["image_prompt"],
                            p["message_text"],
                            p["icon_keyword"]
                        ))
                        if cursor.rowcount > 0:
                            inserted += 1
                    except sqlite3.Error:
                        pass
        finally:
            conn.close()
        return inserted

    def get_prompt_counts(self) -> Dict[str, int]:
        """Return counts of prompts by status."""
        conn = self._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT status, COUNT(*) as count FROM prompts GROUP BY status")
            counts = {row["status"]: row["count"] for row in cursor.fetchall()}
            total = sum(counts.values())
            return {
                "AVAILABLE": counts.get("AVAILABLE", 0),
                "RESERVED": counts.get("RESERVED", 0),
                "USED": counts.get("USED", 0),
                "TOTAL": total
            }
        finally:
            conn.close()

    def assign_prompt_for_task(self, monday_task_id: str, preferred_sheet: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Assign an unused prompt to a task.
        If task already has a reserved prompt, return that existing prompt (preserving assignment).
        """
        conn = self._connect()
        try:
            cursor = conn.cursor()
            # Check existing assignment
            cursor.execute("""
                SELECT * FROM prompts 
                WHERE assigned_task_id = ? AND status IN ('RESERVED', 'USED')
                LIMIT 1
            """, (monday_task_id,))
            existing = cursor.fetchone()
            if existing:
                return dict(existing)

            # Find next available prompt
            query = "SELECT * FROM prompts WHERE status = 'AVAILABLE'"
            params: List[Any] = []
            if preferred_sheet:
                query += " AND sheet_name = ?"
                params.append(preferred_sheet)
            query += " ORDER BY id ASC LIMIT 1"

            cursor.execute(query, tuple(params))
            row = cursor.fetchone()

            # If not found with preferred sheet, try any sheet
            if not row and preferred_sheet:
                cursor.execute("SELECT * FROM prompts WHERE status = 'AVAILABLE' ORDER BY id ASC LIMIT 1")
                row = cursor.fetchone()

            if not row:
                return None

            prompt_id = row["id"]
            with conn:
                conn.execute("""
                    UPDATE prompts 
                    SET status = 'RESERVED', assigned_task_id = ?
                    WHERE id = ?
                """, (monday_task_id, prompt_id))

            cursor.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,))
            return dict(cursor.fetchone())
        finally:
            conn.close()

    def mark_prompt_used(self, prompt_id: int) -> None:
        """Mark prompt as successfully used once task is completed."""
        conn = self._connect()
        try:
            with conn:
                conn.execute("""
                    UPDATE prompts 
                    SET status = 'USED', used_at = ?
                    WHERE id = ?
                """, (self._now(), prompt_id))
        finally:
            conn.close()

    def release_prompt_reservation(self, monday_task_id: str) -> None:
        """Release reserved prompt back to AVAILABLE if task failed completely without reuse."""
        conn = self._connect()
        try:
            with conn:
                conn.execute("""
                    UPDATE prompts 
                    SET status = 'AVAILABLE', assigned_task_id = NULL
                    WHERE assigned_task_id = ? AND status = 'RESERVED'
                """, (monday_task_id,))
        finally:
            conn.close()

    # --- Task Operations ---

    def upsert_discovered_task(self, task_data: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        """
        Insert or get discovered monday task.
        Never stores plaintext password in SQLite.
        Returns (task_dict, is_new).
        """
        now = self._now()
        task_id = str(task_data["monday_task_id"])

        conn = self._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM tasks WHERE monday_task_id = ?", (task_id,))
            existing = cursor.fetchone()

            if existing:
                with conn:
                    cursor.execute("""
                        UPDATE tasks 
                        SET task_name = COALESCE(?, task_name),
                            school_name = COALESCE(?, school_name),
                            spoc_group = COALESCE(?, spoc_group),
                            adobe_email = COALESCE(?, adobe_email),
                            updated_at = ?
                        WHERE monday_task_id = ?
                    """, (
                        task_data.get("task_name"),
                        task_data.get("school_name"),
                        task_data.get("spoc_group"),
                        task_data.get("adobe_email"),
                        now,
                        task_id
                    ))
                cursor.execute("SELECT * FROM tasks WHERE monday_task_id = ?", (task_id,))
                return dict(cursor.fetchone()), False
            else:
                with conn:
                    cursor.execute("""
                        INSERT INTO tasks (
                            monday_task_id, task_name, school_name, spoc_group, 
                            adobe_email, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?)
                    """, (
                        task_id,
                        task_data.get("task_name", ""),
                        task_data.get("school_name", ""),
                        task_data.get("spoc_group", ""),
                        task_data.get("adobe_email", ""),
                        now,
                        now
                    ))
                cursor.execute("SELECT * FROM tasks WHERE monday_task_id = ?", (task_id,))
                return dict(cursor.fetchone()), True
        finally:
            conn.close()

    def get_task(self, monday_task_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve task by monday task ID."""
        conn = self._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM tasks WHERE monday_task_id = ?", (monday_task_id,))
            row = cursor.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def update_task_status(
        self,
        monday_task_id: str,
        status: str,
        prompt_id: Optional[int] = None,
        generated_link: Optional[str] = None,
        form_submitted: Optional[bool] = None,
        monday_updated: Optional[bool] = None,
        error_message: Optional[str] = None,
        increment_retry: bool = False
    ) -> None:
        """Update task progress and state."""
        conn = self._connect()
        try:
            with conn:
                cursor = conn.cursor()
                if prompt_id is not None:
                    cursor.execute("SELECT id FROM prompts WHERE id = ?", (prompt_id,))
                    if not cursor.fetchone():
                        prompt_id = None

                now = self._now()
                updates = ["status = ?", "updated_at = ?"]
                params: List[Any] = [status, now]

                if prompt_id is not None:
                    updates.append("prompt_id = ?")
                    params.append(prompt_id)
                if generated_link is not None:
                    updates.append("generated_link = ?")
                    params.append(generated_link)
                if form_submitted is not None:
                    updates.append("form_submitted = ?")
                    params.append(1 if form_submitted else 0)
                if monday_updated is not None:
                    updates.append("monday_updated = ?")
                    params.append(1 if monday_updated else 0)
                if error_message is not None:
                    updates.append("error_message = ?")
                    params.append(error_message)
                if increment_retry:
                    updates.append("retry_count = retry_count + 1")
                if status == "DONE":
                    updates.append("completed_at = ?")
                    params.append(now)

                params.append(monday_task_id)
                query = f"UPDATE tasks SET {', '.join(updates)} WHERE monday_task_id = ?"

                cursor.execute(query, tuple(params))
                if cursor.rowcount == 0:
                    cursor.execute("""
                        INSERT INTO tasks (
                            monday_task_id, task_name, school_name, spoc_group,
                            adobe_email, status, prompt_id, generated_link,
                            form_submitted, monday_updated, error_message,
                            created_at, updated_at, completed_at
                        ) VALUES (?, '', '', '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        monday_task_id,
                        status,
                        prompt_id,
                        generated_link,
                        1 if form_submitted else 0,
                        1 if monday_updated else 0,
                        error_message,
                        now,
                        now,
                        now if status == "DONE" else None
                    ))
        finally:
            conn.close()

        # Update metrics and prompt usage
        if status == "DONE":
            self.increment_metric(completed=True)
            # Find associated prompt_id if not explicitly passed
            effective_prompt_id = prompt_id
            if effective_prompt_id is None:
                t = self.get_task(monday_task_id)
                if t and t.get("prompt_id"):
                    effective_prompt_id = t["prompt_id"]
            if effective_prompt_id is not None:
                self.mark_prompt_used(effective_prompt_id)
        elif status == "FAILED":
            self.increment_metric(failed=True)

    def get_task_checkpoint(self, monday_task_id: str) -> Dict[str, Any]:
        """Retrieve full checkpoint state for a task to support resilient resumption."""
        t = self.get_task(monday_task_id)
        return t or {}

    def save_task_checkpoint(
        self,
        monday_task_id: str,
        checkpoint_state: str,
        prompt_id: Optional[int] = None,
        generated_link: Optional[str] = None,
        form_submitted: Optional[bool] = None,
        monday_updated: Optional[bool] = None,
        error_message: Optional[str] = None
    ) -> None:
        """Save a discrete workflow state checkpoint for resilient resumption without duplicate work."""
        self.update_task_status(
            monday_task_id=monday_task_id,
            status=checkpoint_state,
            prompt_id=prompt_id,
            generated_link=generated_link,
            form_submitted=form_submitted,
            monday_updated=monday_updated,
            error_message=error_message
        )

    # --- Daily Metrics ---

    def increment_metric(self, completed: bool = False, failed: bool = False, target: int = 220) -> None:
        """Record daily completion / failure metrics for the current date."""
        today = date.today().isoformat()
        now = self._now()

        conn = self._connect()
        try:
            with conn:
                conn.execute("""
                    INSERT INTO daily_metrics (metric_date, target_count, completed_count, failed_count, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(metric_date) DO UPDATE SET
                        completed_count = completed_count + excluded.completed_count,
                        failed_count = failed_count + excluded.failed_count,
                        updated_at = excluded.updated_at
                """, (
                    today,
                    target,
                    1 if completed else 0,
                    1 if failed else 0,
                    now,
                    now
                ))
        finally:
            conn.close()

    def get_daily_metrics(self, metric_date: Optional[str] = None) -> Dict[str, Any]:
        """Fetch metrics for a given date (defaults to today)."""
        target_date = metric_date or date.today().isoformat()
        conn = self._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM daily_metrics WHERE metric_date = ?", (target_date,))
            row = cursor.fetchone()
            if row:
                return dict(row)
            return {
                "metric_date": target_date,
                "target_count": 220,
                "completed_count": 0,
                "failed_count": 0
            }
        finally:
            conn.close()

    def get_all_tasks_summary(self) -> Dict[str, Any]:
        """Get summary breakdown of all tasks in database."""
        conn = self._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT status, COUNT(*) as count FROM tasks GROUP BY status")
            status_counts = {row["status"]: row["count"] for row in cursor.fetchall()}
            return status_counts
        finally:
            conn.close()

    def export_tasks_csv(self, output_path: str) -> int:
        """Export completed/failed tasks to a CSV report. Returns count of rows exported."""
        import csv
        conn = self._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT 
                    t.monday_task_id, t.task_name, t.school_name, t.spoc_group,
                    t.adobe_email, t.status, t.generated_link, t.form_submitted,
                    t.monday_updated, t.error_message, t.retry_count,
                    t.created_at, t.completed_at,
                    p.sheet_name, p.row_index, p.icon_keyword
                FROM tasks t
                LEFT JOIN prompts p ON t.prompt_id = p.id
                ORDER BY t.created_at DESC
            """)
            rows = cursor.fetchall()

            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow([
                    "monday_task_id", "task_name", "school_name", "spoc_group",
                    "adobe_email", "status", "generated_link", "form_submitted",
                    "monday_updated", "error_message", "retry_count",
                    "created_at", "completed_at", "prompt_sheet", "prompt_row", "icon_keyword"
                ])
                for r in rows:
                    writer.writerow(list(r))
            return len(rows)
        finally:
            conn.close()

    def get_uncertain_count(self) -> int:
        """Count tasks in uncertain state awaiting reconciliation."""
        conn = self._connect()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(DISTINCT monday_task_id) FROM tasks WHERE status = 'UNCERTAIN'")
            task_uncertain = cursor.fetchone()[0]
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='workflow_uncertain'")
            wf_uncertain = 0
            if cursor.fetchone():
                cursor.execute("SELECT COUNT(DISTINCT task_id) FROM workflow_uncertain")
                wf_uncertain = cursor.fetchone()[0]
            return max(task_uncertain, wf_uncertain)
        except Exception:
            return 0
        finally:
            conn.close()
