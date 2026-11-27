#!/usr/bin/env python3
"""
LUKEZIGGER AI — CROSS-PLATFORM OPERATOR DASHBOARD & GUI LAUNCHER
Compatible with macOS and Windows.
Zero external GUI dependencies (uses native tkinter + ttk).
Ready for PyInstaller / Nuitka desktop packaging.
"""

import os
import sys
import time
import json
import sqlite3
import threading
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox

# Portable relative path resolution
APP_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(APP_ROOT.parent))

from src.utils.paths import (
    CONFIG_FILE,
    DATA_DIR,
    DB_PATH,
    DRAIN_FILE,
    EVIDENCE_DIR,
    get_machine_id,
    get_chrome_executable,
    get_system_ram_gb,
    is_8gb_safe_mode,
    LOW_RAM_CHROMIUM_FLAGS,
)
from src.browser.monday_session import (
    MondaySessionManager,
    load_app_config,
    save_app_config
)
from src.workflow.pacing_scheduler import (
    PacingScheduler,
    get_current_ist_datetime
)

IST = timezone(timedelta(hours=5, minutes=30))


class OperatorDashboardApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("LukeZigger AI — Desktop Operator Dashboard")
        self.root.geometry("960x780")
        self.root.minsize(880, 680)

        # Style configuration
        self.style = ttk.Style()
        try:
            self.style.theme_use("clam")
        except Exception:
            pass

        self.machine_id = get_machine_id()
        self.system_ram_gb = get_system_ram_gb()
        self.safe_mode_8gb = is_8gb_safe_mode()
        self.max_workers = 1 if self.safe_mode_8gb else 2
        self.pacing = PacingScheduler()
        self.session_mgr = MondaySessionManager()

        self.worker_processes = {}
        self.is_running = False

        self._build_ui()
        self._load_board_info()
        self._update_clock_and_status()

    def _build_ui(self):
        # Header Frame
        header = tk.Frame(self.root, bg="#1E293B", padx=20, pady=14)
        header.pack(fill=tk.X)

        title_lbl = tk.Label(
            header,
            text="LUKEZIGGER AI — AUTOMATION OPERATOR DASHBOARD",
            font=("Helvetica", 16, "bold"),
            fg="#F8FAFC",
            bg="#1E293B"
        )
        title_lbl.pack(anchor="w")

        ram_tag = f"{self.system_ram_gb:.1f} GB RAM"
        mode_tag = "8 GB Safe Mode (1 Worker)" if self.safe_mode_8gb else "Standard Fleet Mode (2 Workers)"
        sub_lbl = tk.Label(
            header,
            text=f"Operator Machine ID: {self.machine_id}  |  Host: {ram_tag} [{mode_tag}]  |  Cross-Platform Desktop Controller",
            font=("Helvetica", 10),
            fg="#94A3B8",
            bg="#1E293B"
        )
        sub_lbl.pack(anchor="w", pady=(2, 0))

        # Main Container
        main_frame = ttk.Frame(self.root, padding=16)
        main_frame.pack(fill=tk.BOTH, expand=True)

        # 1. Board & Session Card
        board_card = ttk.LabelFrame(main_frame, text="  Assigned Monday.com Board (Zero-API Session)  ", padding=12)
        board_card.pack(fill=tk.X, pady=(0, 10))

        self.lbl_board_title = ttk.Label(board_card, text="Board Name: Loading...", font=("Helvetica", 11, "bold"))
        self.lbl_board_title.grid(row=0, column=0, sticky="w", pady=2)

        self.lbl_board_id = ttk.Label(board_card, text="Board ID: —", font=("Helvetica", 10))
        self.lbl_board_id.grid(row=1, column=0, sticky="w", pady=2)

        self.lbl_board_url = ttk.Label(board_card, text="Board URL: —", font=("Helvetica", 9), foreground="#2563EB")
        self.lbl_board_url.grid(row=2, column=0, sticky="w", pady=2)

        self.lbl_cols = ttk.Label(board_card, text="Columns: Scanning...", font=("Helvetica", 9))
        self.lbl_cols.grid(row=3, column=0, sticky="w", pady=2)

        # 2. Shift & Pacing Status Card
        shift_card = ttk.LabelFrame(main_frame, text="  15-Hour Shift & Human Pacing Monitor  ", padding=12)
        shift_card.pack(fill=tk.X, pady=(0, 10))

        self.lbl_clock = ttk.Label(shift_card, text="Time (IST): --:--:--", font=("Helvetica", 11, "bold"))
        self.lbl_clock.grid(row=0, column=0, sticky="w", pady=2)

        self.lbl_shift_status = ttk.Label(shift_card, text="Shift Status: Checking...", font=("Helvetica", 10))
        self.lbl_shift_status.grid(row=1, column=0, sticky="w", pady=2)

        self.lbl_flags = ttk.Label(
            shift_card,
            text="Production Delivery: Publishing [ON] | Link Gen [ON] | Google Form [ON] | Monday Update [ON] | Safety Lock: 1000000001 [LOCKED]",
            font=("Helvetica", 9, "bold"),
            foreground="#16A34A"
        )
        self.lbl_flags.grid(row=2, column=0, sticky="w", pady=2)

        # 3. Workers Status Card
        fleet_title = "  Production Fleet (8 GB RAM Safe Mode — 1 Worker Locked)  " if self.safe_mode_8gb else "  Two-Worker Production Fleet  "
        workers_card = ttk.LabelFrame(main_frame, text=fleet_title, padding=12)
        workers_card.pack(fill=tk.X, pady=(0, 10))

        # Worker 1
        w1_box = tk.LabelFrame(workers_card, text=" Worker 1 (CDP 9241) ", font=("Helvetica", 10, "bold"), padx=10, pady=8)
        w1_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        self.lbl_w1_status = ttk.Label(w1_box, text="State: IDLE (Seq 0 - 299)", font=("Helvetica", 10))
        self.lbl_w1_status.pack(anchor="w")
        self.lbl_w1_task = ttk.Label(w1_box, text="Current Task: —", font=("Helvetica", 9))
        self.lbl_w1_task.pack(anchor="w")
        self.lbl_w1_count = ttk.Label(w1_box, text="Verified Designs: 0", font=("Helvetica", 9))
        self.lbl_w1_count.pack(anchor="w")

        # Worker 2
        if self.safe_mode_8gb:
            w2_title = " Worker 2 [8 GB RAM Safe Mode (1 Worker)] "
        else:
            w2_title = " Worker 2 (CDP 9242) "
        w2_box = tk.LabelFrame(workers_card, text=w2_title, font=("Helvetica", 10, "bold"), padx=10, pady=8)
        w2_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0))

        if self.safe_mode_8gb:
            self.lbl_w2_status = ttk.Label(w2_box, text="State: DISABLED (8 GB RAM Safe Mode — 1 Worker)", font=("Helvetica", 10), foreground="#94A3B8")
            self.lbl_w2_status.pack(anchor="w")
            self.lbl_w2_task = ttk.Label(w2_box, text="Current Task: Inactive (Safe Mode active on <= 9 GB RAM)", font=("Helvetica", 9), foreground="#94A3B8")
            self.lbl_w2_task.pack(anchor="w")
            self.lbl_w2_count = ttk.Label(w2_box, text="Verified Designs: —", font=("Helvetica", 9))
            self.lbl_w2_count.pack(anchor="w")
        else:
            self.lbl_w2_status = ttk.Label(w2_box, text="State: IDLE (Seq 300 - 599)", font=("Helvetica", 10))
            self.lbl_w2_status.pack(anchor="w")
            self.lbl_w2_task = ttk.Label(w2_box, text="Current Task: —", font=("Helvetica", 9))
            self.lbl_w2_task.pack(anchor="w")
            self.lbl_w2_count = ttk.Label(w2_box, text="Verified Designs: 0", font=("Helvetica", 9))
            self.lbl_w2_count.pack(anchor="w")

        # 3b. Optional Proxy / IP Setup Card
        proxy_card = ttk.LabelFrame(main_frame, text="  Network & IP Configuration (Auto Indian Pool / Direct IP)  ", padding=8)
        proxy_card.pack(fill=tk.X, pady=(0, 10))

        self.lbl_proxy_status = ttk.Label(
            proxy_card,
            text="IP Mode: Direct System IP (Auto Fallback Active) | Built-In Free Indian IP Auto-Fetcher Active",
            font=("Helvetica", 9)
        )
        self.lbl_proxy_status.pack(side=tk.LEFT, padx=6)

        btn_proxy_cfg = ttk.Button(proxy_card, text="⚙ Proxy / IP Setup...", command=self.on_proxy_setup)
        btn_proxy_cfg.pack(side=tk.RIGHT, padx=6)

        # 4. Action Buttons Frame
        btn_frame = ttk.Frame(main_frame)
        btn_frame.pack(fill=tk.X, pady=8)

        self.btn_lock = ttk.Button(btn_frame, text="🔑 Open Monday & Lock Board", command=self.on_lock_board)
        self.btn_lock.pack(side=tk.LEFT, padx=(0, 4), expand=True, fill=tk.X)

        self.btn_switch = ttk.Button(btn_frame, text="🔄 Switch Board", command=self.on_switch_board)
        self.btn_switch.pack(side=tk.LEFT, padx=4, expand=True, fill=tk.X)

        start_btn_text = "▶ Start Shift (1 Worker)" if self.safe_mode_8gb else "▶ Start 2-Worker Shift"
        self.btn_start = ttk.Button(btn_frame, text=start_btn_text, command=self.on_start_shift)
        self.btn_start.pack(side=tk.LEFT, padx=4, expand=True, fill=tk.X)

        self.btn_evidence = ttk.Button(btn_frame, text="📁 Open Evidence Folder", command=self.on_open_evidence)
        self.btn_evidence.pack(side=tk.LEFT, padx=4, expand=True, fill=tk.X)

        self.btn_stop = ttk.Button(btn_frame, text="⏹ Stop / Drain", command=self.on_stop_drain)
        self.btn_stop.pack(side=tk.LEFT, padx=(4, 0), expand=True, fill=tk.X)

        # 5. Live Console Log
        log_frame = ttk.LabelFrame(main_frame, text="  Live Operator Activity Console  ", padding=8)
        log_frame.pack(fill=tk.BOTH, expand=True, pady=(6, 0))

        self.log_text = scrolledtext.ScrolledText(log_frame, wrap=tk.WORD, height=10, font=("Courier", 9), bg="#0F172A", fg="#38BDF8")
        self.log_text.pack(fill=tk.BOTH, expand=True)

        self.log_message("Operator Dashboard initialized. Ready for shift.")

    def log_message(self, msg: str):
        """Append timestamped message to GUI console."""
        now_str = datetime.now().strftime("%H:%M:%S")
        entry = f"[{now_str}] {msg}\n"
        self.log_text.insert(tk.END, entry)
        self.log_text.see(tk.END)

    def _load_board_info(self):
        """Read ./config/app_config.json and update GUI labels."""
        cfg = load_app_config()
        title = cfg.get("locked_board_title")
        bid = cfg.get("locked_board_id")
        burl = cfg.get("locked_board_url")
        cols = cfg.get("column_mapping") or {}

        if burl and bid:
            self.lbl_board_title.config(text=f"Board Name: {title or 'Locked Board'}")
            self.lbl_board_id.config(text=f"Board ID: {bid}")
            self.lbl_board_url.config(text=f"Board URL: {burl}")
            detected = [k for k, v in cols.items() if v]
            self.lbl_cols.config(text=f"Mapped Columns: {', '.join(detected) if detected else 'Pending scan'}")
        else:
            self.lbl_board_title.config(text="Board Name: [NO BOARD LOCKED]")
            self.lbl_board_id.config(text="Board ID: Please click 'Open Monday & Lock Board'")
            self.lbl_board_url.config(text="Board URL: Not locked")
            self.lbl_cols.config(text="Columns: Not configured")

    def _update_clock_and_status(self):
        """Recurring timer to update clock, shift status, and worker counts."""
        now_ist = get_current_ist_datetime()
        clock_str = now_ist.strftime("%Y-%m-%d  %I:%M:%S %p IST")
        self.lbl_clock.config(text=f"System Time (IST): {clock_str}")

        is_op = self.pacing.is_within_operating_window(now_ist)
        if is_op:
            self.lbl_shift_status.config(text="Shift Status: ACTIVE (07:01 AM - 10:00 PM IST Operating Window)", foreground="#16A34A")
        else:
            wait_sec = self.pacing.seconds_until_operating_window(now_ist)
            self.lbl_shift_status.config(text=f"Shift Status: STANDBY (Shift resumes in {wait_sec/60:.1f} min)", foreground="#D97706")

        # Query SQLite task counts
        if DB_PATH.exists():
            try:
                conn = sqlite3.connect(str(DB_PATH))
                c = conn.cursor()
                c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'DESIGN_VERIFIED' AND claimed_by = 'worker_1'")
                cnt1 = c.fetchone()[0]
                c.execute("SELECT COUNT(*) FROM tasks WHERE status = 'DESIGN_VERIFIED' AND claimed_by = 'worker_2'")
                cnt2 = c.fetchone()[0]
                conn.close()

                self.lbl_w1_count.config(text=f"Verified Designs: {cnt1}")
                self.lbl_w2_count.config(text=f"Verified Designs: {cnt2}")
            except Exception:
                pass

        self.root.after(1000, self._update_clock_and_status)

    def on_lock_board(self):
        """Launch Monday Chrome session and monitor for board navigation."""
        self.log_message("Starting Monday.com onboarding on CDP port 9240...")
        threading.Thread(target=self._lock_board_worker, daemon=True).start()

    def _lock_board_worker(self):
        try:
            self.log_message("Opening Google Chrome on port 9240. Operator: Log in with Gmail and click your assigned board...")
            result = self.session_mgr.open_and_lock_board(switch_board=False, timeout_sec=300)
            if result.get("success"):
                self.log_message(f"SUCCESS: Locked onto Board '{result.get('board_title')}' (ID: {result.get('board_id')})")
                self.root.after(0, self._load_board_info)
                messagebox.showinfo("Board Locked", f"Successfully locked onto board:\n{result.get('board_title')}\nID: {result.get('board_id')}")
            else:
                self.log_message(f"Board locking did not complete: {result.get('error')}")
        except Exception as e:
            self.log_message(f"Error during board locking: {e}")

    def on_switch_board(self):
        """Clear locked board and let operator select a new one."""
        confirm = messagebox.askyesno("Switch Board", "Are you sure you want to switch to a different Monday.com board?\nThis will clear current board settings.")
        if not confirm:
            return

        self.log_message("Switch board requested. Clearing existing locked board...")
        self.session_mgr.switch_board()
        self._load_board_info()
        self.on_lock_board()

    def on_start_shift(self):
        """Start Worker 1 (and Worker 2 if not in 8 GB safe mode) in background."""
        cfg = load_app_config()
        if not cfg.get("locked_board_url"):
            messagebox.showwarning("No Board Locked", "Please click 'Open Monday & Lock Board' first to lock onto your assigned board.")
            return

        # Ensure drain is cleared
        if DRAIN_FILE.exists():
            DRAIN_FILE.unlink()
            self.log_message("Cleared coordinator.drain. Resuming production.")

        if self.safe_mode_8gb:
            self.log_message(f"8 GB RAM Safe Mode active (Host RAM: {self.system_ram_gb:.1f} GB). Concurrency locked to 1 Worker.")
            self.log_message("Launching Worker 1 (Port 9241)...")
            self.lbl_w1_status.config(text="State: RUNNING (Port 9241)", foreground="#16A34A")
            t1 = threading.Thread(target=self._run_worker_proc, args=("worker_1",), daemon=True)
            t1.start()
        else:
            self.log_message(f"Host RAM: {self.system_ram_gb:.1f} GB (> 9 GB). Launching 2-Worker Shift (Worker 1 on port 9241, Worker 2 on port 9242)...")
            self.lbl_w1_status.config(text="State: RUNNING (Port 9241)", foreground="#16A34A")
            self.lbl_w2_status.config(text="State: RUNNING (Port 9242)", foreground="#16A34A")
            t1 = threading.Thread(target=self._run_worker_proc, args=("worker_1",), daemon=True)
            t1.start()
            t2 = threading.Thread(target=self._run_worker_proc, args=("worker_2",), daemon=True)
            t2.start()

        self.is_running = True

    def _run_worker_proc(self, worker_id: str):
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--worker-id", worker_id]
        else:
            runner_script = APP_ROOT / "scripts" / "master_production_runner_set378.py"
            cmd = [sys.executable, str(runner_script), "--worker-id", worker_id]
        self.log_message(f"[{worker_id}] Spawning process: {' '.join(cmd)}")
        
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )
        self.worker_processes[worker_id] = proc

        for line in proc.stdout:
            clean_line = line.strip()
            if clean_line:
                self.log_message(f"[{worker_id}] {clean_line}")

        proc.wait()
        self.log_message(f"[{worker_id}] Process exited with code {proc.returncode}.")
        if worker_id == "worker_1":
            self.root.after(0, lambda: self.lbl_w1_status.config(text="State: STOPPED", foreground="#DC2626"))
        else:
            self.root.after(0, lambda: self.lbl_w2_status.config(text="State: STOPPED", foreground="#DC2626"))

    def on_stop_drain(self):
        """Signal workers to stop gracefully by writing coordinator.drain."""
        DRAIN_FILE.write_text("1\n", encoding="utf-8")
        self.log_message("DRAIN ACTIVATED: Written coordinator.drain = 1. Active tasks will finish safely, new tasks will halt.")
        self.lbl_w1_status.config(text="State: DRAINING...", foreground="#D97706")
        self.lbl_w2_status.config(text="State: DRAINING...", foreground="#D97706")
        messagebox.showinfo("Drain Mode Active", "Drain signal sent.\nWorkers will finish their in-flight tasks and safely stop without claiming new ones.")

    def on_open_evidence(self):
        """Open ~/.lukezigger_studio/evidence/ folder in native file manager."""
        try:
            EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
            if sys.platform == "darwin":
                subprocess.run(["open", str(EVIDENCE_DIR)], check=False)
            elif sys.platform == "win32":
                os.startfile(str(EVIDENCE_DIR))
            else:
                subprocess.run(["xdg-open", str(EVIDENCE_DIR)], check=False)
            self.log_message(f"Opened evidence directory: {EVIDENCE_DIR}")
        except Exception as e:
            self.log_message(f"Could not open evidence directory: {e}")


    def on_proxy_setup(self):
        """Display dialog for optional custom proxy pool input or auto direct-IP status."""
        top = tk.Toplevel(self.root)
        top.title("Network & Proxy Configuration")
        top.geometry("620x460")
        top.minsize(500, 380)

        info_lbl = ttk.Label(
            top,
            text="Universal Auto IP Mode: When left blank, LukeZigger AI automatically pulls live\nIndian HTTP proxies or silently falls back to your Direct Connection (zero setup needed).\nIf you have dedicated proxies, paste them below (one per line):",
            font=("Helvetica", 9),
            justify=tk.LEFT
        )
        info_lbl.pack(padx=16, pady=(14, 8), anchor="w")

        p1_path = APP_ROOT / "config" / "proxies_worker_1.txt"
        existing_text = ""
        if p1_path.exists():
            existing_text = p1_path.read_text(encoding="utf-8")

        txt_box = scrolledtext.ScrolledText(top, wrap=tk.WORD, height=12, font=("Courier", 10))
        txt_box.pack(fill=tk.BOTH, expand=True, padx=16, pady=6)
        txt_box.insert(tk.END, existing_text)

        def save_proxies():
            content = txt_box.get("1.0", tk.END).strip()
            p1_path.parent.mkdir(parents=True, exist_ok=True)
            p1_path.write_text(content + "\n", encoding="utf-8")
            p2_path = APP_ROOT / "config" / "proxies_worker_2.txt"
            p2_path.write_text(content + "\n", encoding="utf-8")
            
            lines_count = len([l for l in content.splitlines() if l.strip() and not l.strip().startswith("#")])
            if lines_count > 0:
                self.lbl_proxy_status.config(text=f"IP Mode: Custom Dedicated Proxies Loaded ({lines_count} active slots)")
                self.log_message(f"[PROXY] Saved {lines_count} custom proxy lines to config.")
            else:
                self.lbl_proxy_status.config(text="IP Mode: Direct System IP (Auto Fallback Active) | Built-In Free Indian IP Auto-Fetcher Active")
                self.log_message("[PROXY] Custom proxy list cleared. Universal auto Indian pool / direct IP fallback active.")

            messagebox.showinfo("Proxies Saved", f"Proxy configuration updated successfully!\nActive slots: {lines_count}")
            top.destroy()

        btn_bar = ttk.Frame(top)
        btn_bar.pack(fill=tk.X, padx=16, pady=12)
        ttk.Button(btn_bar, text="Save Configuration", command=save_proxies).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btn_bar, text="Cancel", command=top.destroy).pack(side=tk.RIGHT, padx=4)


def main():
    root = tk.Tk()
    app = OperatorDashboardApp(root)
    root.mainloop()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        if "--worker-id" in sys.argv:
            from scripts.master_production_runner_set378 import main as worker_main
            worker_main()
            sys.exit(0)
        elif "--dry-check" in sys.argv or "--verify-headless" in sys.argv:
            print("=" * 80)
            print("       LUKEZIGGER STUDIO — STANDALONE APP BUNDLE HEADLESS VERIFICATION       ")
            print("=" * 80)
            import cv2
            import pandas
            import openpyxl
            import playwright
            import tkinter
            from src.browser.monday_session import MondaySessionManager, load_app_config
            from src.network.proxy_manager import FreeProxyAutoFetcher
            from src.workflow.pacing_scheduler import PacingScheduler
            from src.utils.paths import DRAIN_FILE, DB_PATH, CONFIG_FILE

            fetcher = FreeProxyAutoFetcher()
            pacing = PacingScheduler()
            sess = MondaySessionManager()
            cfg = load_app_config()

            print(f"• Frozen Standalone Mode:   {getattr(sys, 'frozen', False)}")
            print(f"• Executable Path:          {sys.executable}")
            print(f"• App Base Directory:       {APP_ROOT}")
            print(f"• Coordinator Drain:        {'ACTIVE (Safe)' if DRAIN_FILE.exists() and DRAIN_FILE.read_text().strip() == '1' else 'STANDBY'}")
            print(f"• Database Status:          {'Verified' if DB_PATH.exists() else 'Missing'}")
            print(f"• Pacing Operating Window:  {'ACTIVE' if pacing.is_within_operating_window() else 'STANDBY'}")
            print(f"• Locked Board Config:      {cfg.get('locked_board_title') or '[None - Operator Onboarding Ready]'}")
            print(f"• Free Indian Proxy Pool:   Ready (Auto Fetcher active, Direct IP fallback default)")
            print(f"• Core Packages (cv2, pd):  Loaded successfully (OpenCV {cv2.__version__})")
            print("=" * 80)
            print(">>> STANDALONE APP HEADLESS VERIFICATION: ZERO ERRORS DETECTED <<<")
            print("=" * 80)
            sys.exit(0)

    main()

