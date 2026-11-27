"""
Shared fixtures for the public portfolio copy of the test suite.

Some tests check private client assets that are deliberately NOT published:
the client's prompt workbook (.xlsx), the student inventory CSV, the production
SQLite database, the launchd plist, a frozen V1 install and its backups. Those
tests are skipped with the reason "PRIVATE CLIENT ASSET ABSENT" when the asset is
missing, so the public suite runs cleanly, and they run normally on the operator
machine where the assets exist.

Set LZ_ISOLATED_ROOT to point the suite at a real install; by default it uses
this repository folder.
"""
import os
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent
ISOLATED_ROOT = Path(os.environ.get("LZ_ISOLATED_ROOT", REPO_ROOT))
HANDOVER_ROOT = ISOLATED_ROOT.parent

if str(ISOLATED_ROOT) not in sys.path:
    sys.path.insert(0, str(ISOLATED_ROOT))

PRIVATE = "PRIVATE CLIENT ASSET ABSENT: "


def prompt_workbook_present() -> bool:
    roots = [ISOLATED_ROOT, ISOLATED_ROOT.parent]
    return any(p.is_file() for r in roots for p in r.glob("Prompt Excel*.xlsx"))


def production_db_present() -> bool:
    """True only for a real production DB: the file exists and has completed tasks.
    (Other tests can leave an empty DB file behind; that must not count.)"""
    import sqlite3
    db = ISOLATED_ROOT / "data" / "v2_coordinator.db"
    if not db.is_file() or db.stat().st_size == 0:
        return False
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
            return conn.execute("SELECT count(*) FROM tasks WHERE status = 'DONE'").fetchone()[0] > 0
    except sqlite3.Error:
        return False


def requires(condition: bool, what: str):
    return pytest.mark.skipif(not condition, reason=PRIVATE + what)


requires_prompt_workbook = requires(prompt_workbook_present(), "client prompt workbook (Prompt Excel*.xlsx)")
requires_student_inventory = requires(
    (HANDOVER_ROOT / "BATCH382_STUDENT_INVENTORY.csv").is_file(), "student inventory CSV (BATCH382_STUDENT_INVENTORY.csv)")
requires_production_db = requires(production_db_present(), "production SQLite DB (data/v2_coordinator.db)")
requires_frozen_v1 = requires(
    (HANDOVER_ROOT / "LukeZigger-Adobe-Agent-macOS-AppleSilicon").is_dir(), "frozen V1 install directory")
requires_v1_backup = requires(
    (HANDOVER_ROOT / "backups").is_dir(), "V1 pre-migration backup directory")
requires_launchd_plist = requires(
    any((Path.home() / "Library" / "LaunchAgents").glob("com.lukezigger*.plist")), "production launchd plist")
requires_macos_plutil = pytest.mark.skipif(
    shutil.which("plutil") is None, reason=PRIVATE + "macOS plutil tool (macOS-only)")
requires_production_sources = requires(
    production_db_present() and prompt_workbook_present(),
    "production DB and workbook used by multi-source reconciliation")
