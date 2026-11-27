"""Lightweight Tkinter desktop user interface for LukeZigger Adobe Automation Agent."""

import os
import queue
import logging
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from src.config import AppConfig
from src.orchestrator import AutomationOrchestrator

logger = logging.getLogger(__name__)


class AgentApp:
    """Tkinter Desktop Application for managing and monitoring automation tasks."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("LukeZigger Adobe Automation Agent v1")
        self.root.geometry("860x650")
        self.root.minsize(760, 560)

        # Config & Orchestrator
        self.config = AppConfig.load()
        self.orchestrator = AutomationOrchestrator(self.config)

        # Message queue for thread-safe UI updates
        self.msg_queue = queue.Queue()

        # Connect orchestrator callbacks
        self.orchestrator.on_status_update = self._enqueue_status
        self.orchestrator.on_metrics_update = self._enqueue_metrics
        self.orchestrator.approval_callback = self._prompt_approval

        # Build UI layout
        self._build_ui()

        # Initial metrics refresh
        self._refresh_metrics_display()

        # Start periodic queue polling
        self.root.after(100, self._process_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        """Construct the Tkinter interface components."""
        # Style configuration
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        # Top Header Banner
        header_frame = ttk.Frame(self.root, padding="10 8 10 8")
        header_frame.pack(fill=tk.X)

        title_lbl = ttk.Label(
            header_frame,
            text="LukeZigger Adobe Automation Agent",
            font=("Segoe UI", 14, "bold")
        )
        title_lbl.pack(side=tk.LEFT)

        self.pilot_var = tk.BooleanVar(value=self.config.pilot_mode)
        pilot_chk = ttk.Checkbutton(
            header_frame,
            text="Pilot Mode (1-Task Test with Approvals)",
            variable=self.pilot_var,
            command=self._on_pilot_toggle
        )
        pilot_chk.pack(side=tk.RIGHT, padx=5)

        # Metrics Card Frame
        metrics_frame = ttk.LabelFrame(self.root, text="Daily Performance & Target", padding="10 8 10 8")
        metrics_frame.pack(fill=tk.X, padx=10, pady=5)

        # Grid of metric counters
        ttk.Label(metrics_frame, text="Daily Target:", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky=tk.W, padx=5, pady=4)
        self.target_var = tk.StringVar(value=str(self.config.daily_target))
        self.target_entry = ttk.Entry(metrics_frame, textvariable=self.target_var, width=8)
        self.target_entry.grid(row=0, column=1, sticky=tk.W, padx=5, pady=4)
        ttk.Button(metrics_frame, text="Set Target", command=self._on_set_target).grid(row=0, column=2, sticky=tk.W, padx=5, pady=4)

        ttk.Label(metrics_frame, text="Completed:", font=("Segoe UI", 9, "bold")).grid(row=0, column=3, sticky=tk.W, padx=15, pady=4)
        self.completed_lbl = ttk.Label(metrics_frame, text="0", font=("Segoe UI", 11, "bold"), foreground="#008000")
        self.completed_lbl.grid(row=0, column=4, sticky=tk.W, padx=5, pady=4)

        ttk.Label(metrics_frame, text="Failed:", font=("Segoe UI", 9, "bold")).grid(row=0, column=5, sticky=tk.W, padx=15, pady=4)
        self.failed_lbl = ttk.Label(metrics_frame, text="0", font=("Segoe UI", 11, "bold"), foreground="#d90000")
        self.failed_lbl.grid(row=0, column=6, sticky=tk.W, padx=5, pady=4)

        ttk.Label(metrics_frame, text="Uncertain:", font=("Segoe UI", 9, "bold")).grid(row=0, column=7, sticky=tk.W, padx=15, pady=4)
        self.uncertain_lbl = ttk.Label(metrics_frame, text="0", font=("Segoe UI", 11, "bold"), foreground="#d35400")
        self.uncertain_lbl.grid(row=0, column=8, sticky=tk.W, padx=5, pady=4)

        ttk.Label(metrics_frame, text="Prompts Avail / Total:", font=("Segoe UI", 9, "bold")).grid(row=0, column=9, sticky=tk.W, padx=15, pady=4)
        self.prompts_lbl = ttk.Label(metrics_frame, text="0 / 0", font=("Segoe UI", 9))
        self.prompts_lbl.grid(row=0, column=10, sticky=tk.W, padx=5, pady=4)

        # Control Buttons Frame
        btn_frame = ttk.Frame(self.root, padding="10 5 10 5")
        btn_frame.pack(fill=tk.X, padx=10)

        self.btn_start = ttk.Button(btn_frame, text="▶ Start", command=self._on_start)
        self.btn_start.pack(side=tk.LEFT, padx=4)

        self.btn_login_test = ttk.Button(btn_frame, text="🔑 Test Login Only", command=self._on_test_login_only)
        self.btn_login_test.pack(side=tk.LEFT, padx=4)

        self.btn_pause = ttk.Button(btn_frame, text="⏸ Pause", command=self._on_pause, state=tk.DISABLED)
        self.btn_pause.pack(side=tk.LEFT, padx=4)

        self.btn_resume = ttk.Button(btn_frame, text="⏵ Resume", command=self._on_resume, state=tk.DISABLED)
        self.btn_resume.pack(side=tk.LEFT, padx=4)

        self.btn_stop = ttk.Button(btn_frame, text="⏹ Stop", command=self._on_stop, state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT, padx=4)

        self.btn_export = ttk.Button(btn_frame, text="📥 Export CSV Report", command=self._on_export_csv)
        self.btn_export.pack(side=tk.RIGHT, padx=4)

        # Status Banner
        status_frame = ttk.Frame(self.root, padding="10 4 10 4")
        status_frame.pack(fill=tk.X, padx=10)

        ttk.Label(status_frame, text="Current Status:", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        self.status_lbl = ttk.Label(status_frame, text="Idle - Ready to begin", font=("Segoe UI", 9), foreground="#333333")
        self.status_lbl.pack(side=tk.LEFT, padx=8)

        # Notebook Tabs: Live Activity Log and Error Summary
        notebook = ttk.Notebook(self.root)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        # Tab 1: Live Activity Log
        log_tab = ttk.Frame(notebook)
        notebook.add(log_tab, text="Live Activity Log")

        self.log_text = tk.Text(log_tab, wrap=tk.WORD, font=("Consolas", 9), bg="#1e1e1e", fg="#dcdcdc")
        log_scroll = ttk.Scrollbar(log_tab, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Tab 2: Error Summary
        error_tab = ttk.Frame(notebook)
        notebook.add(error_tab, text="Error Summary")

        self.error_text = tk.Text(error_tab, wrap=tk.WORD, font=("Consolas", 9), bg="#2d1c1c", fg="#ff9999")
        error_scroll = ttk.Scrollbar(error_tab, orient=tk.VERTICAL, command=self.error_text.yview)
        self.error_text.configure(yscrollcommand=error_scroll.set)
        error_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.error_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    # --- Button Callbacks ---

    def _on_start(self) -> None:
        """Start the pipeline."""
        self.btn_start.config(state=tk.DISABLED)
        self.btn_login_test.config(state=tk.DISABLED)
        self.btn_pause.config(state=tk.NORMAL)
        self.btn_resume.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)

        single_mode = self.pilot_var.get()
        self.config.pilot_mode = single_mode
        self._append_log(f"Starting automation pipeline (Pilot Mode = {single_mode})...")

        try:
            self.orchestrator.start_pipeline(single_task_only=single_mode)
        except RuntimeError as err:
            if "R4_RELEASE_INTERLOCK" in str(err):
                self._append_error(str(err))
                messagebox.showwarning(
                    "Production Release Interlock Active",
                    "Production pipeline is safety-interlocked pending UI contract live confirmation.\n\n"
                    "Use '🔑 Test Login Only' to verify account access, or use 'SUPERVISED_TEST_RUN.bat' on test resources."
                )
                self._on_stop()
            else:
                raise

    def _on_test_login_only(self) -> None:
        """Start Login-Only Pilot Mode (verifies authentication without modifying designs or boards)."""
        self.btn_start.config(state=tk.DISABLED)
        self.btn_login_test.config(state=tk.DISABLED)
        self.btn_pause.config(state=tk.DISABLED)
        self.btn_resume.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)

        self._append_log("Starting LOGIN-ONLY PILOT MODE (Verifying Adobe authentication only)...")
        self.status_lbl.config(text="Running Login-Only Pilot...", foreground="#0055aa")
        self.orchestrator.start_pipeline(single_task_only=True, login_only=True)

    def _on_pause(self) -> None:
        """Pause pipeline."""
        self.orchestrator.pause()
        self.btn_pause.config(state=tk.DISABLED)
        self.btn_resume.config(state=tk.NORMAL)

    def _on_resume(self) -> None:
        """Resume pipeline."""
        self.orchestrator.resume()
        self.btn_pause.config(state=tk.NORMAL)
        self.btn_resume.config(state=tk.DISABLED)

    def _on_stop(self) -> None:
        """Stop pipeline."""
        self.orchestrator.stop()
        self.btn_start.config(state=tk.NORMAL)
        self.btn_pause.config(state=tk.DISABLED)
        self.btn_resume.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.DISABLED)

    def _on_set_target(self) -> None:
        """Update daily target count."""
        try:
            val = int(self.target_var.get())
            if val <= 0:
                raise ValueError()
            self.config.daily_target = val
            self.config.save()
            messagebox.showinfo("Target Updated", f"Daily target set to {val}.")
        except ValueError:
            messagebox.showerror("Invalid Input", "Please enter a valid positive integer.")

    def _on_pilot_toggle(self) -> None:
        """Update pilot mode setting."""
        self.config.pilot_mode = self.pilot_var.get()
        self.config.require_form_approval = self.pilot_var.get()
        self.config.require_monday_approval = self.pilot_var.get()
        self.config.save()

    def _on_export_csv(self) -> None:
        """Export tasks CSV report."""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"automation_report_{timestamp}.csv"
        file_path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            initialfile=default_name
        )
        if file_path:
            count = self.orchestrator.db.export_tasks_csv(file_path)
            messagebox.showinfo("Report Exported", f"Exported {count} tasks to:\n{file_path}")

    # --- Thread-Safe Queue and Callbacks ---

    def _enqueue_status(self, task_id: str, message: str) -> None:
        self.msg_queue.put(("STATUS", task_id, message))

    def _enqueue_metrics(self, metrics: dict) -> None:
        self.msg_queue.put(("METRICS", metrics))

    def _prompt_approval(self, task_id: str, action: str) -> bool:
        """
        Show dialog asking user for approval before performing real live actions
        or confirming login verification.
        Runs on GUI thread.
        """
        if "ADOBE LOGIN VERIFIED" in action:
            messagebox.showinfo(
                "ADOBE LOGIN VERIFIED",
                f"ADOBE LOGIN VERIFIED!\n\nTask: {task_id}\n\nThe Adobe account authenticated successfully.\nThe isolated Chrome Incognito window is currently open for your visual inspection.\n\nClick OK when you are satisfied to close the test window."
            )
            return True

        res = messagebox.askyesno(
            "User Approval Required",
            f"Pilot Mode Action Confirmation:\n\nTask: {task_id}\nAction: {action}\n\nDo you approve executing this action?"
        )
        return bool(res)

    def _process_queue(self) -> None:
        """Read and process queued UI update messages."""
        try:
            while not self.msg_queue.empty():
                item = self.msg_queue.get_nowait()
                msg_type = item[0]

                if msg_type == "STATUS":
                    _, task_id, msg = item
                    if "ADOBE LOGIN VERIFIED" in msg:
                        self.status_lbl.config(text="ADOBE LOGIN VERIFIED", foreground="#008000")
                    else:
                        self.status_lbl.config(text=f"[{task_id}] {msg}", foreground="#333333")
                    self._append_log(f"[{task_id}] {msg}")
                    if "error" in msg.lower() or "failed" in msg.lower():
                        self._append_error(f"[{task_id}] {msg}")

                elif msg_type == "METRICS":
                    _, metrics = item
                    self.completed_lbl.config(text=str(metrics.get("completed_count", 0)))
                    self.failed_lbl.config(text=str(metrics.get("failed_count", 0)))

            # Also refresh prompt counts periodically
            self._refresh_metrics_display()

            # Reset button state if pipeline stopped
            if not self.orchestrator._running:
                self.btn_start.config(state=tk.NORMAL)
                self.btn_login_test.config(state=tk.NORMAL)
                self.btn_pause.config(state=tk.DISABLED)
                self.btn_resume.config(state=tk.DISABLED)
                self.btn_stop.config(state=tk.DISABLED)

        except Exception as err:
            logger.debug(f"Queue processing error: {err}")

        self.root.after(200, self._process_queue)

    def _append_log(self, text: str) -> None:
        now_str = datetime.now().strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{now_str}] {text}\n")
        self.log_text.see(tk.END)

    def _append_error(self, text: str) -> None:
        now_str = datetime.now().strftime("%H:%M:%S")
        self.error_text.insert(tk.END, f"[{now_str}] {text}\n")
        self.error_text.see(tk.END)

    def _refresh_metrics_display(self) -> None:
        counts = self.orchestrator.db.get_prompt_counts()
        self.prompts_lbl.config(text=f"{counts['AVAILABLE']} / {counts['TOTAL']}")
        uncertain = self.orchestrator.db.get_uncertain_count()
        self.uncertain_lbl.config(text=str(uncertain))

    def _on_close(self) -> None:
        """Handle application close event cleanly."""
        if self.orchestrator._running:
            if messagebox.askyesno("Exit Confirmation", "Automation pipeline is currently running. Stop and exit?"):
                self.orchestrator.stop()
                self.root.destroy()
        else:
            self.root.destroy()


def run_gui():
    """Launch the Desktop GUI application."""
    root = tk.Tk()
    app = AgentApp(root)
    root.mainloop()


if __name__ == "__main__":
    run_gui()

