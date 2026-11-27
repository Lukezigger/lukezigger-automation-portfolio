#!/usr/bin/env python3
"""
LukeZigger AI — Prompt Rotation Engine
Manages the four-week prompt rotation from client Excel workbook:
  'Prompt Excel - Team Client(1).xlsx'

Rules:
1. Worksheets: Week 1, Week 2, Week 3, Week 4.
2. Columns: Col A (Image Prompt), Col B (Main Message), Col C (Icon Search Query).
   A, B, C must always be from the exact same worksheet and row.
3. Rotation Sequence (400-Login Cycle):
   - 1–100   -> Week 1 (Rows 2–101)
   - 101–200 -> Week 2 (Rows 2–101)
   - 201–300 -> Week 3 (Rows 2–101)
   - 301–400 -> Week 4 (Intended rows 2–101; Row 101 is missing in workbook)
   - 401+    -> Return to Week 1, Row 2
4. Missing-Row Safeguard:
   Week 4 Row 101 (Login 400) is held safely without fabricating unapproved content.
5. Two-Worker Concurrency Safety:
   Shared atomic sequence allocation via SQLite BEGIN IMMEDIATE.
   Retries reuse the originally assigned sequence, row, and background color.
6. Background Variation:
   Complementary, aesthetically suitable palette ensuring no consecutive shipments
   share the same background color.
"""

import sys
import os
import json
import sqlite3
import threading
import logging
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timezone
import openpyxl

logger = logging.getLogger("PromptRotationEngine")

# 15-Color Palette matching Adobe Express background suggestions
# High contrast with yellow text panels (#FFDE59), yellow circle badges, and dark text.
PALETTE_15 = [
    "#AE72F9",  # Style 1: Soft Lavender / Violet (original reference)
    "#4D96FF",  # Style 2: Vibrant Cerulean Sky Blue
    "#6BCB77",  # Style 3: Pastel Mint Green
    "#FF6B6B",  # Style 4: Coral / Soft Rose Red
    "#FF9F45",  # Style 5: Warm Apricot / Amber
    "#9B59B6",  # Style 6: Royal Amethyst Purple
    "#00C49F",  # Style 7: Tropical Teal / Turquoise
    "#E056FD",  # Style 8: Bright Lilac
    "#38D9A9",  # Style 9: Seafoam Mint Green
    "#F368E0",  # Style 10: Radiant Orchid Pink
    "#54A0FF",  # Style 11: Electric Sky Blue
    "#5F27CD",  # Style 12: Iris / Deep Purple
    "#10AC84",  # Style 13: Mountain Meadow Green
    "#EE5253",  # Style 14: Sunset Crimson Coral
    "#0ABDE3",  # Style 15: Bright Cyan / Ocean Blue
]
BACKGROUND_PALETTE = PALETTE_15

FONTS_10 = [
    "Fredoka",                    # Style 1: Friendly rounded display font
    "Sniglet Regular",            # Style 2: Playful kid-friendly font
    "Hobo Std Medium",            # Style 3: Classic cheerful display font
    "Indie Flower Regular",       # Style 4: Handwritten organic casual font
    "Myriad Std Tilt",            # Style 5: Stylized angled sans-serif
    "Banshee Std Regular",        # Style 6: Expressive bold decorative font
    "Protest Revolution Regular", # Style 7: Expressive brush headline
    "Joschmi Regular",            # Style 8: Clean retro modern headline
    "Bungee Regular",             # Style 9: Heavy all-caps block headline
    "Adobe Handwriting Ernie",    # Style 10: Authentic youthful handwriting
]


def get_palette_15_color(global_sequence: int) -> str:
    """Return background hex for global_sequence using the 15-color non-repeating rule."""
    s = (global_sequence - 1) if global_sequence >= 1 else global_sequence
    return PALETTE_15[(s + (s // 400)) % 15]


def get_fonts_10_name(global_sequence: int) -> str:
    """Return heading font name for global_sequence using the 10-font rotation rule."""
    s = (global_sequence - 1) if global_sequence >= 1 else global_sequence
    return FONTS_10[(s + ((s // 400) * 3)) % 10]


class PromptRotationEngine:
    """Thread-safe, process-safe engine managing Excel prompt allocation and rotation."""

    def __init__(
        self,
        workbook_path: Optional[Path] = None,
        db_path: Optional[Path] = None
    ):
        self._lock = threading.Lock()
        self.workbook_path = self._locate_workbook(workbook_path)
        self.db_path = self._locate_db(db_path)
        
        self.sheets_data: Dict[str, List[Dict[str, Any]]] = {}
        self.total_populated_rows = 0
        self.load_workbook()
        self._init_database()

    def _locate_workbook(self, path: Optional[Path]) -> Path:
        if path and Path(path).exists():
            return Path(path)
        candidates = [
            Path("Prompt Excel - Team Client(1).xlsx"),
            Path("Prompt Excel - Team Client.xlsx"),
            Path(__file__).resolve().parent.parent.parent / "Prompt Excel - Team Client(1).xlsx",
            Path(__file__).resolve().parent.parent.parent / "Prompt Excel - Team Client.xlsx",
            Path(__file__).resolve().parent.parent.parent.parent / "Prompt Excel - Team Client(1).xlsx",
            Path(__file__).resolve().parent.parent.parent.parent / "Prompt Excel - Team Client.xlsx"
        ]
        for c in candidates:
            if c.exists():
                return c.resolve()
        raise FileNotFoundError("Could not locate Prompt Excel workbook in workspace!")

    def _locate_db(self, path: Optional[Path]) -> Path:
        if path:
            p = Path(path).resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            return p
        candidates = [
            Path(__file__).resolve().parent.parent.parent / "data" / "v2_coordinator.db",
            Path("data/v2_coordinator.db")
        ]
        for c in candidates:
            if c.exists():
                return c.resolve()
        # Fallback to creating in default location
        default_p = Path(__file__).resolve().parent.parent.parent / "data" / "v2_coordinator.db"
        default_p.parent.mkdir(parents=True, exist_ok=True)
        return default_p.resolve()

    def load_workbook(self):
        """Loads and parses all 4 worksheets from the Excel workbook."""
        with self._lock:
            logger.info(f"Loading Prompt Excel from {self.workbook_path}...")
            wb = openpyxl.load_workbook(str(self.workbook_path), data_only=True)
            required_sheets = ["Week 1", "Week 2", "Week 3", "Week 4"]
            for s in required_sheets:
                if s not in wb.sheetnames:
                    raise ValueError(f"Required worksheet '{s}' not found in {self.workbook_path}!")

            self.sheets_data = {}
            self.total_populated_rows = 0

            for s_name in required_sheets:
                ws = wb[s_name]
                rows = []
                # Data rows start at row 2 (row 1 is header)
                for r_idx, r in enumerate(ws.iter_rows(min_row=2, max_col=3, values_only=True), start=2):
                    col_a = str(r[0]).strip() if r[0] is not None else ""
                    col_b = str(r[1]).strip() if r[1] is not None else ""
                    col_c = str(r[2]).strip() if r[2] is not None else ""

                    if col_a or col_b or col_c:
                        rows.append({
                            "excel_row": r_idx,
                            "prompt_col_a": col_a,
                            "prompt_col_b": col_b,
                            "prompt_col_c": col_c
                        })

                self.sheets_data[s_name] = rows
                self.total_populated_rows += len(rows)
                logger.info(f"Loaded worksheet '{s_name}': {len(rows)} populated prompt rows.")

            logger.info(f"Total populated prompt rows across all worksheets: {self.total_populated_rows}")

    def _init_database(self):
        """Initializes tables for persistent sequence tracking and prompt allocation."""
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        c = conn.cursor()
        c.execute("PRAGMA journal_mode=WAL;")

        # Sequence tracker table (singleton row name='global_production')
        c.execute("""
            CREATE TABLE IF NOT EXISTS sequence_tracker (
                name TEXT PRIMARY KEY,
                last_sequence INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT
            );
        """)
        c.execute("INSERT OR IGNORE INTO sequence_tracker (name, last_sequence) VALUES ('global_production', 0);")

        # Persistent prompt allocations table
        c.execute("""
            CREATE TABLE IF NOT EXISTS prompt_allocations (
                pulse_id TEXT PRIMARY KEY,
                batch_id TEXT,
                global_sequence INTEGER UNIQUE,
                worksheet TEXT,
                excel_row INTEGER,
                prompt_col_a TEXT,
                prompt_col_b TEXT,
                prompt_col_c TEXT,
                background_hex TEXT,
                status TEXT DEFAULT 'ALLOCATED',
                allocated_at TEXT
            );
        """)

        # Check and migrate columns in tasks table if tasks table exists
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tasks';")
        if c.fetchone():
            c.execute("PRAGMA table_info(tasks);")
            existing_cols = [col[1] for col in c.fetchall()]
            cols_to_add = [
                ("global_sequence", "INTEGER"),
                ("worksheet", "TEXT"),
                ("excel_row", "INTEGER"),
                ("background_hex", "TEXT")
            ]
            for col_name, col_type in cols_to_add:
                if col_name not in existing_cols:
                    try:
                        c.execute(f"ALTER TABLE tasks ADD COLUMN {col_name} {col_type};")
                        logger.info(f"Migrated tasks table: added column {col_name} ({col_type})")
                    except Exception as e:
                        logger.warning(f"Note on adding column {col_name}: {e}")

        conn.commit()
        conn.close()

    def get_mapping_for_sequence(self, sequence: int) -> Dict[str, Any]:
        """
        Pure calculation function mapping a 1-indexed global sequence number
        to its 4-week Excel worksheet and row, with background color.
        
        Sequence 1–100   -> Week 1, Rows 2–101
        Sequence 101–200 -> Week 2, Rows 2–101
        Sequence 201–300 -> Week 3, Rows 2–101
        Sequence 301–400 -> Week 4, Rows 2–101 (Intended)
        Sequence 401+    -> Return to Week 1, Row 2 (Cycle modulo 400)
        """
        assert sequence >= 1, f"Sequence must be >= 1, got {sequence}"
        cycle_idx = (sequence - 1) % 400  # 0 to 399

        if cycle_idx < 100:
            sheet_name = "Week 1"
            row_idx_in_sheet = cycle_idx
        elif cycle_idx < 200:
            sheet_name = "Week 2"
            row_idx_in_sheet = cycle_idx - 100
        elif cycle_idx < 300:
            sheet_name = "Week 3"
            row_idx_in_sheet = cycle_idx - 200
        else:
            sheet_name = "Week 4"
            row_idx_in_sheet = cycle_idx - 300

        # Select background color: 15-color non-repeating palette
        # Ensures no background color repeats within last 15 consecutive logins
        bg_hex = get_palette_15_color(sequence)
        font_name = get_fonts_10_name(sequence)

        sheet_rows = self.sheets_data.get(sheet_name, [])
        if row_idx_in_sheet >= len(sheet_rows):
            # Missing-row safeguard (e.g. Login 400 / Week 4 Row 101)
            excel_row_num = row_idx_in_sheet + 2
            return {
                "status": "HOLD_MISSING_WEEK4_ROW101",
                "sequence": sequence,
                "cycle_index": cycle_idx,
                "worksheet": sheet_name,
                "excel_row": excel_row_num,
                "prompt_col_a": None,
                "prompt_col_b": None,
                "prompt_col_c": None,
                "background_hex": bg_hex,
                "error": f"Worksheet '{sheet_name}' Row {excel_row_num} is not populated in workbook. Held safely without fabricating."
            }

        row_data = sheet_rows[row_idx_in_sheet]
        return {
            "status": "OK",
            "sequence": sequence,
            "cycle_index": cycle_idx,
            "worksheet": sheet_name,
            "excel_row": row_data["excel_row"],
            "prompt_col_a": row_data["prompt_col_a"],
            "prompt_col_b": row_data["prompt_col_b"],
            "prompt_col_c": row_data["prompt_col_c"],
            "background_hex": bg_hex,
            "font_name": font_name,
            "error": None
        }

    def get_task_prompts(self, pulse_id: str, batch_id: str = "SET378") -> Dict[str, Any]:
        """Convenience method to retrieve or allocate prompts for a pulse."""
        alloc = self.allocate_task_prompt(pulse_id, batch_id)
        seq = alloc.get("sequence", 0)
        alloc["heading_font"] = get_fonts_10_name(seq)
        return alloc

    def allocate_task_prompt(self, pulse_id: str, batch_id: str) -> Dict[str, Any]:
        """
        Atomically allocates a unique global sequence number and Excel prompt package
        to a student shipment.
        
        Guarantees:
        - If task was already allocated, returns existing assignment (retry-safe, no renumbering).
        - Worker 1 and Worker 2 CANNOT receive the same sequence number (SQLite BEGIN IMMEDIATE).
        - Global sequence is strictly monotonic and persists across batches and restarts.
        - Updates tasks table so task coordinator immediately serves correct package.
        """
        pulse_id = str(pulse_id)
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            c = conn.cursor()

            try:
                # 1. Check for existing allocation
                c.execute("""
                    SELECT pulse_id, batch_id, global_sequence, worksheet, excel_row,
                           prompt_col_a, prompt_col_b, prompt_col_c, background_hex, status
                    FROM prompt_allocations
                    WHERE pulse_id = ?;
                """, (pulse_id,))
                existing = c.fetchone()
                if existing:
                    conn.close()
                    logger.info(f"Task {pulse_id} reuses existing allocation: Seq #{existing[2]} ({existing[3]} Row {existing[4]}, BG: {existing[8]})")
                    return {
                        "status": existing[9],
                        "pulse_id": existing[0],
                        "batch_id": existing[1],
                        "sequence": existing[2],
                        "worksheet": existing[3],
                        "excel_row": existing[4],
                        "prompt_col_a": existing[5],
                        "prompt_col_b": existing[6],
                        "prompt_col_c": existing[7],
                        "background_hex": existing[8]
                    }

                # 2. Acquire lock and claim next sequence atomically
                c.execute("BEGIN IMMEDIATE;")
                c.execute("SELECT last_sequence FROM sequence_tracker WHERE name = 'global_production';")
                row = c.fetchone()
                last_seq = row[0] if row else 0
                next_seq = last_seq + 1

                # 3. Compute mapping
                mapping = self.get_mapping_for_sequence(next_seq)
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

                if mapping["status"] == "HOLD_MISSING_WEEK4_ROW101":
                    # Do not advance counter; record hold
                    c.execute("ROLLBACK;")
                    conn.close()
                    logger.warning(f"Task {pulse_id} cannot be allocated: {mapping['error']}")
                    return mapping

                # 4. Insert allocation
                c.execute("""
                    INSERT INTO prompt_allocations (
                        pulse_id, batch_id, global_sequence, worksheet, excel_row,
                        prompt_col_a, prompt_col_b, prompt_col_c, background_hex,
                        status, allocated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ALLOCATED', ?);
                """, (
                    pulse_id, batch_id, next_seq, mapping["worksheet"], mapping["excel_row"],
                    mapping["prompt_col_a"], mapping["prompt_col_b"], mapping["prompt_col_c"],
                    mapping["background_hex"], now_iso
                ))

                # 5. Update sequence counter
                c.execute("""
                    UPDATE sequence_tracker
                    SET last_sequence = ?, updated_at = ?
                    WHERE name = 'global_production';
                """, (next_seq, now_iso))

                # 6. Update tasks table for immediate coordinator consumption if tasks table exists
                c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tasks';")
                if c.fetchone():
                    c.execute("""
                        UPDATE tasks
                        SET prompt_col_a = ?,
                            prompt_col_b = ?,
                            prompt_col_c = ?,
                            background_hex = ?,
                            worksheet = ?,
                            excel_row = ?,
                            global_sequence = ?
                        WHERE pulse_id = ?;
                    """, (
                        mapping["prompt_col_a"], mapping["prompt_col_b"], mapping["prompt_col_c"],
                        mapping["background_hex"], mapping["worksheet"], mapping["excel_row"],
                        next_seq, pulse_id
                    ))

                c.execute("COMMIT;")
                conn.close()

                logger.info(
                    f"Allocated Task {pulse_id} ({batch_id}): Seq #{next_seq} -> "
                    f"'{mapping['worksheet']}' Row {mapping['excel_row']} (BG: {mapping['background_hex']}, Icon: '{mapping['prompt_col_c']}')"
                )
                return {
                    "status": "OK",
                    "pulse_id": pulse_id,
                    "batch_id": batch_id,
                    "sequence": next_seq,
                    "worksheet": mapping["worksheet"],
                    "excel_row": mapping["excel_row"],
                    "prompt_col_a": mapping["prompt_col_a"],
                    "prompt_col_b": mapping["prompt_col_b"],
                    "prompt_col_c": mapping["prompt_col_c"],
                    "background_hex": mapping["background_hex"]
                }

            except Exception as e:
                try:
                    c.execute("ROLLBACK;")
                except Exception:
                    pass
                conn.close()
                logger.error(f"Error during atomic prompt allocation for {pulse_id}: {e}", exc_info=True)
                raise

    def get_status(self) -> Dict[str, Any]:
        """Returns comprehensive status metadata for reporting."""
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        c = conn.cursor()
        c.execute("SELECT last_sequence FROM sequence_tracker WHERE name = 'global_production';")
        row = c.fetchone()
        current_seq = row[0] if row else 0

        c.execute("SELECT pulse_id, worksheet, excel_row, background_hex FROM prompt_allocations ORDER BY global_sequence DESC LIMIT 1;")
        last_alloc = c.fetchone()
        conn.close()

        current_sheet = last_alloc[1] if last_alloc else "Week 1"
        current_row = last_alloc[2] if last_alloc else 2
        last_pulse = last_alloc[0] if last_alloc else None

        return {
            "workbook_loaded": True,
            "workbook_path": str(self.workbook_path),
            "worksheets_detected": list(self.sheets_data.keys()),
            "total_populated_prompt_rows": self.total_populated_rows,
            "missing_week4_row101_handling": "SAFELY_HELD_WITHOUT_FABRICATION",
            "global_sequence_counter": current_seq,
            "current_assigned_worksheet": current_sheet,
            "current_assigned_row": current_row,
            "last_allocated_pulse_id": last_pulse
        }


# Global singleton instance
_engine_instance: Optional[PromptRotationEngine] = None

def get_prompt_engine() -> PromptRotationEngine:
    global _engine_instance
    if _engine_instance is None:
        _engine_instance = PromptRotationEngine()
    return _engine_instance


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    engine = get_prompt_engine()
    status = engine.get_status()
    print("Prompt Rotation Engine Status:")
    for k, v in status.items():
        print(f"  {k}: {v}")
