"""
Cross-platform path resolution, system runtime paths, and asset resolution.
Guarantees zero hardcoded user paths so code runs portably on macOS and Windows.
Forces all runtime files (DB, logs, evidence, profiles) into ~/.lukezigger_studio/
while reading bundled assets from sys._MEIPASS when frozen.
"""

import os
import sys
import uuid
import shutil
import platform
import subprocess
from pathlib import Path

# Resolve base directories
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    BUNDLE_ROOT = Path(sys._MEIPASS)
    APP_ROOT = BUNDLE_ROOT
else:
    APP_ROOT = Path(__file__).resolve().parent.parent.parent
    BUNDLE_ROOT = APP_ROOT

WORKSPACE_ROOT = APP_ROOT.parent

# Central runtime directory: ~/.lukezigger_studio/
STUDIO_HOME = Path.home() / ".lukezigger_studio"
CONFIG_DIR = STUDIO_HOME / "config"
DATA_DIR = STUDIO_HOME / "data"
PROFILES_DIR = STUDIO_HOME / "profiles"
EVIDENCE_DIR = STUDIO_HOME / "evidence"
LOGINS_DIR = EVIDENCE_DIR / "logins"
LOGS_DIR = STUDIO_HOME / "logs"

CONFIG_FILE = CONFIG_DIR / "app_config.json"
MACHINE_ID_FILE = CONFIG_DIR / "machine_id.txt"
DB_PATH = DATA_DIR / "v2_coordinator.db"
DRAIN_FILE = DATA_DIR / "coordinator.drain"

MONDAY_SESSION_DIR = PROFILES_DIR / "monday_session"
WORKER_1_PROFILE_DIR = PROFILES_DIR / "worker_1"
WORKER_2_PROFILE_DIR = PROFILES_DIR / "worker_2"

# Ensure all essential runtime directories exist
for d in [STUDIO_HOME, CONFIG_DIR, DATA_DIR, PROFILES_DIR, EVIDENCE_DIR, LOGINS_DIR, LOGS_DIR, MONDAY_SESSION_DIR, WORKER_1_PROFILE_DIR, WORKER_2_PROFILE_DIR]:
    d.mkdir(parents=True, exist_ok=True)

# Initial seeding from bundle/repo if missing in STUDIO_HOME
def _seed_initial_runtime():
    try:
        bundled_db = APP_ROOT / "data" / "v2_coordinator.db"
        if bundled_db.exists() and not DB_PATH.exists():
            shutil.copy2(bundled_db, DB_PATH)

        bundled_cfg = APP_ROOT / "config" / "app_config.json"
        if bundled_cfg.exists() and not CONFIG_FILE.exists():
            shutil.copy2(bundled_cfg, CONFIG_FILE)

        for p_file in ["proxies.txt", "proxies_worker_1.txt", "proxies_worker_2.txt"]:
            bundled_p = APP_ROOT / "config" / p_file
            target_p = CONFIG_DIR / p_file
            if bundled_p.exists() and not target_p.exists():
                shutil.copy2(bundled_p, target_p)

        # Seed monday_session profile if present in app_root but missing in studio_home
        bundled_mon = APP_ROOT / "profiles" / "monday_session"
        if bundled_mon.exists() and not any(MONDAY_SESSION_DIR.iterdir()):
            for item in bundled_mon.iterdir():
                dst = MONDAY_SESSION_DIR / item.name
                if item.is_dir():
                    shutil.copytree(item, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dst)
    except Exception:
        pass

_seed_initial_runtime()


def get_asset_path(relative_path: str) -> Path:
    """Resolve bundled assets checking sys._MEIPASS when frozen, then APP_ROOT."""
    rel = Path(relative_path)
    name = rel.name

    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass_base = Path(sys._MEIPASS)
        for cand in [
            meipass_base / rel,
            meipass_base / name,
            meipass_base / "src" / rel,
            meipass_base / "data" / name,
            meipass_base / "src" / "browser" / name,
            meipass_base / "src" / "workflow" / name,
        ]:
            if cand.exists():
                return cand

    for cand in [
        APP_ROOT / rel,
        APP_ROOT / "src" / rel,
        APP_ROOT / "src" / "browser" / name,
        APP_ROOT / "src" / "workflow" / name,
        APP_ROOT / "data" / name,
    ]:
        if cand.exists():
            return cand

    matches = list(APP_ROOT.rglob(name))
    if matches:
        return matches[0]

    return APP_ROOT / rel


def get_system_ram_gb() -> float:
    """Detect total system physical RAM in gigabytes."""
    system = platform.system().lower()
    if system == "darwin":
        try:
            mem_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"]).strip())
            return mem_bytes / (1024 ** 3)
        except Exception:
            pass
    try:
        import psutil
        return psutil.virtual_memory().total / (1024 ** 3)
    except Exception:
        pass
    return 16.0


def is_8gb_safe_mode() -> bool:
    """Returns True if host machine has <= 9.0 GB RAM."""
    return get_system_ram_gb() <= 9.0


LOW_RAM_CHROMIUM_FLAGS = [
    "--disable-dev-shm-usage",
    "--renderer-process-limit=2",
    "--js-flags=--max-old-space-size=1024",
]


def get_machine_id() -> str:
    """Retrieve or generate persistent unique machine identifier for the operator."""
    if MACHINE_ID_FILE.exists():
        mid = MACHINE_ID_FILE.read_text(encoding="utf-8").strip()
        if mid:
            return mid
    new_id = f"OPERATOR-{uuid.uuid4().hex[:8].upper()}"
    MACHINE_ID_FILE.write_text(new_id + "\n", encoding="utf-8")
    return new_id


def get_chrome_executable() -> str:
    """Find installed Google Chrome binary across macOS, Windows, and Linux."""
    system = platform.system().lower()

    # 1. Environment override
    if os.environ.get("CHROME_PATH") and Path(os.environ["CHROME_PATH"]).exists():
        return os.environ["CHROME_PATH"]

    # 2. macOS candidates
    if system == "darwin":
        candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome").expanduser(),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
        for c in candidates:
            if c.exists():
                return str(c)

    # 3. Windows candidates
    elif system == "windows":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("PROGRAMFILES", "C:\\Program Files")
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)")
        candidates = [
            Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe" if local_app_data else None,
        ]
        for c in candidates:
            if c and c.exists():
                return str(c)

    # 4. Linux / Fallback
    else:
        for cmd in ["google-chrome", "google-chrome-stable", "chromium-browser", "chromium"]:
            which_res = subprocess.run(["which", cmd], capture_output=True, text=True)
            if which_res.returncode == 0 and which_res.stdout.strip():
                return which_res.stdout.strip()

    # Standard fallback
    return "google-chrome" if system != "darwin" else "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
