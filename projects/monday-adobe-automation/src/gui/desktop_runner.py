"""
Dual-Agent Desktop Automation Runner.
Manages two fully isolated worker threads (Agent 1 and Agent 2) with:
- Independent Chrome CDP ports (9233/9232 for Agent 1; 9243/9242 for Agent 2).
- Independent browser profiles (lz_cdp_adobe_worker_1, lz_cdp_adobe_worker_2).
- Atomic student claiming via TaskCoordinator (zero overlap).
- Individual Start, Pause, Resume, Stop controls per agent.
- Master Start Both / Pause Both / Stop Both controls.
- Safe rate calculation (individual + combined).
"""

import os
import sys
import time
import json
import logging
import threading
import queue
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from src.platform import get_platform_adapter
from src.workflow.task_coordinator import TaskCoordinator

logger = logging.getLogger("DualDesktopRunner")


class RunnerState:
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    PAUSING = "PAUSING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    COMPLETED = "COMPLETED"


class WorkerInstance:
    """Represents one isolated automation worker instance."""

    def __init__(
        self,
        worker_id: str,
        name: str,
        adobe_port: int,
        monday_port: int,
        event_queue: queue.Queue
    ):
        self.worker_id = worker_id
        self.name = name
        self.adobe_port = adobe_port
        self.monday_port = monday_port
        self.queue = event_queue

        self.state = RunnerState.IDLE
        self.current_student: Optional[Dict[str, Any]] = None
        self.current_step_num: int = 0
        self.current_step_desc: str = "Ready"

        self.session_completed: int = 0
        self.session_failed: int = 0
        self.session_start_time: Optional[float] = None

        self._thread: Optional[threading.Thread] = None
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.pause_event.set()

    @property
    def profile_name(self) -> str:
        return f"lz_cdp_adobe_{self.worker_id}"

    def get_rate(self) -> float:
        if not self.session_start_time or self.session_completed == 0:
            return 0.0
        elapsed_hrs = max((time.time() - self.session_start_time) / 3600.0, 0.001)
        return round(self.session_completed / elapsed_hrs, 2)


class MultiDesktopRunner:
    """Orchestrates Agent 1, Agent 2, and Agent 3 isolated worker threads."""

    def __init__(self, event_queue: queue.Queue, target_count: int = 150):
        self.queue = event_queue
        self.target_count = target_count
        self.platform_adapter = get_platform_adapter()
        self.hw_info = self.platform_adapter.probe_hardware()
        self.coordinator = TaskCoordinator(target_count=target_count)

        # Worker 1: Ports 9233 (Adobe) & 9232 (Monday)
        self.worker_1 = WorkerInstance(
            worker_id="worker_1",
            name="Agent 1",
            adobe_port=9233,
            monday_port=9232,
            event_queue=self.queue
        )

        # Worker 2: Ports 9243 (Adobe) & 9242 (Monday)
        self.worker_2 = WorkerInstance(
            worker_id="worker_2",
            name="Agent 2",
            adobe_port=9243,
            monday_port=9242,
            event_queue=self.queue
        )

        # Worker 3: Ports 9253 (Adobe) & 9252 (Monday)
        self.worker_3 = WorkerInstance(
            worker_id="worker_3",
            name="Agent 3",
            adobe_port=9253,
            monday_port=9252,
            event_queue=self.queue
        )

        self.workers = {
            "worker_1": self.worker_1,
            "worker_2": self.worker_2,
            "worker_3": self.worker_3
        }

    def _emit_event(self, event_type: str, data: Dict[str, Any]) -> None:
        try:
            self.queue.put_nowait({
                "type": event_type,
                "data": data,
                "timestamp": time.time()
            })
        except Exception:
            pass

    def start_worker(self, worker_id: str) -> bool:
        worker = self.workers.get(worker_id)
        if not worker:
            return False

        if worker.state in (RunnerState.RUNNING, RunnerState.PAUSING):
            logger.warning(f"[{worker.name}] Worker is already active.")
            return False

        if worker.state == RunnerState.PAUSED:
            return self.resume_worker(worker_id)

        # Concurrency safety check based on actual hardware RAM
        active_workers = [w for w in self.workers.values() if w.state == RunnerState.RUNNING]
        total_ram = self.hw_info.get("total_ram_gb", 4.0)

        if total_ram <= 4.5 and len(active_workers) >= 1:
            logger.warning(
                f"RAM Safety Policy: System has {total_ram} GB RAM. "
                "Running multiple workers simultaneously is restricted to machines with >= 8 GB RAM (e.g. MacBook Air M4)."
            )
            self._emit_event("RAM_SAFETY_WARNING", {
                "message": f"Hardware has {total_ram} GB RAM (minimum 8 GB required for 2+ workers). Dual/Triple workers are authorized on MacBook Air M4 (16 GB)."
            })
            return False

        if total_ram < 14.0 and len(active_workers) >= 2:
            logger.warning(
                f"RAM Safety Policy: System has {total_ram} GB RAM. "
                "Running 3 workers simultaneously is restricted to machines with >= 16 GB Unified Memory (MacBook Air M4)."
            )
            self._emit_event("RAM_SAFETY_WARNING", {
                "message": f"Hardware has {total_ram} GB RAM. Triple-worker execution requires 16 GB Unified Memory (MacBook Air M4)."
            })
            return False

        worker.stop_event.clear()
        worker.pause_event.set()
        if not worker.session_start_time:
            worker.session_start_time = time.time()
        worker.state = RunnerState.RUNNING

        worker._thread = threading.Thread(target=self._run_worker_loop, args=(worker,), daemon=True)
        worker._thread.start()

        self._emit_event("WORKER_STATE_CHANGED", {
            "worker_id": worker.worker_id,
            "state": worker.state
        })
        logger.info(f"[{worker.name}] Started on Adobe port {worker.adobe_port} (CDP) and Monday port {worker.monday_port}.")
        return True

    def pause_worker(self, worker_id: str) -> bool:
        worker = self.workers.get(worker_id)
        if not worker:
            return False

        if worker.state == RunnerState.RUNNING:
            worker.state = RunnerState.PAUSING
            worker.pause_event.clear()
            self._emit_event("WORKER_STATE_CHANGED", {
                "worker_id": worker.worker_id,
                "state": worker.state
            })
            logger.info(f"[{worker.name}] Pause requested. Will pause cleanly once current student completes.")
            return True
        return False

    def resume_worker(self, worker_id: str) -> bool:
        worker = self.workers.get(worker_id)
        if not worker:
            return False

        if worker.state == RunnerState.PAUSED:
            worker.state = RunnerState.RUNNING
            worker.pause_event.set()
            self._emit_event("WORKER_STATE_CHANGED", {
                "worker_id": worker.worker_id,
                "state": worker.state
            })
            logger.info(f"[{worker.name}] Resumed execution.")
            return True
        return False

    def stop_worker(self, worker_id: str) -> bool:
        worker = self.workers.get(worker_id)
        if not worker:
            return False

        worker.state = RunnerState.STOPPING
        worker.stop_event.set()
        worker.pause_event.set()  # Unblock if paused
        self._emit_event("WORKER_STATE_CHANGED", {
            "worker_id": worker.worker_id,
            "state": worker.state
        })
        logger.info(f"[{worker.name}] Stop requested. Terminating worker thread...")
        return True

    # Master Controls
    def start_all(self) -> None:
        for wid in ("worker_1", "worker_2", "worker_3"):
            self.start_worker(wid)

    def pause_all(self) -> None:
        for wid in ("worker_1", "worker_2", "worker_3"):
            self.pause_worker(wid)

    def resume_all(self) -> None:
        for wid in ("worker_1", "worker_2", "worker_3"):
            self.resume_worker(wid)

    def stop_all(self) -> None:
        for wid in ("worker_1", "worker_2", "worker_3"):
            self.stop_worker(wid)

    # Aliases for 2-worker backward compatibility
    start_both = start_all
    pause_both = pause_all
    resume_both = resume_all
    stop_both = stop_all

    def get_combined_rate(self) -> float:
        total_rate = sum(w.get_rate() for w in self.workers.values())
        return round(total_rate, 2)

    def check_concurrency_safety(self) -> Dict[str, Any]:
        """Check hardware RAM and return concurrency policy guidelines."""
        total_ram = self.hw_info.get("total_ram_gb", 4.0)
        if total_ram <= 4.5:
            max_safe = 1
            msg = f"Single worker enforced ({total_ram} GB RAM on Windows i5)."
        elif total_ram < 14.0:
            max_safe = 2
            msg = f"Up to 2 concurrent workers supported ({total_ram} GB RAM)."
        else:
            max_safe = 3
            msg = f"Up to 3 concurrent workers supported on Apple Silicon ({total_ram} GB Unified Memory)."

        return {
            "ram_gb": total_ram,
            "max_safe_workers": max_safe,
            "recommended_unattended": min(2, max_safe),
            "message": msg
        }

    def _run_worker_loop(self, worker: WorkerInstance) -> None:
        """Isolated execution loop for one worker."""
        from scripts.run_single_student import run_student_task

        logger.info(f"[{worker.name}] Automation thread loop running...")

        while not worker.stop_event.is_set():
            # Check pause state before starting next student
            if not worker.pause_event.is_set():
                worker.state = RunnerState.PAUSED
                self._emit_event("WORKER_STATE_CHANGED", {
                    "worker_id": worker.worker_id,
                    "state": worker.state
                })
                logger.info(f"[{worker.name}] Worker is PAUSED. Waiting for resume signal...")
                worker.pause_event.wait()
                if worker.stop_event.is_set():
                    break
                worker.state = RunnerState.RUNNING
                self._emit_event("WORKER_STATE_CHANGED", {
                    "worker_id": worker.worker_id,
                    "state": worker.state
                })

            # Check if overall target reached
            stats = self.coordinator.get_summary_stats()
            if stats["verified_done"] >= self.target_count:
                logger.info(f"[{worker.name}] Target {self.target_count} reached. Stopping worker.")
                worker.state = RunnerState.COMPLETED
                self._emit_event("WORKER_STATE_CHANGED", {
                    "worker_id": worker.worker_id,
                    "state": worker.state
                })
                break

            # 1. Atomically claim next student task
            claimed_task = self.coordinator.claim_next_student(worker.worker_id)
            if not claimed_task:
                logger.info(f"[{worker.name}] No pending students available to claim. Stopping worker.")
                worker.state = RunnerState.COMPLETED
                self._emit_event("WORKER_STATE_CHANGED", {
                    "worker_id": worker.worker_id,
                    "state": worker.state
                })
                break

            pulse_id = claimed_task["pulse_id"]
            worker.current_student = claimed_task
            worker.current_step_num = 1
            worker.current_step_desc = "Claimed & Initializing"

            self._emit_event("STUDENT_START", {
                "worker_id": worker.worker_id,
                "pulse_id": pulse_id,
                "task_name": claimed_task.get("task_name", ""),
                "current_done": stats["verified_done"],
                "target": self.target_count
            })

            # Define step progress callback
            def on_step(pid: str, step_num: int, step_desc: str):
                worker.current_step_num = step_num
                worker.current_step_desc = step_desc
                self._emit_event("STUDENT_STEP_PROGRESS", {
                    "worker_id": worker.worker_id,
                    "pulse_id": pid,
                    "step_num": step_num,
                    "step_desc": step_desc
                })

            start_t = time.time()
            success = False
            error_msg = None

            try:
                success = run_student_task(
                    pulse_id=pulse_id,
                    verify_only=False,
                    adobe_port=worker.adobe_port,
                    monday_port=worker.monday_port,
                    worker_id=worker.worker_id,
                    on_step_callback=on_step
                )
            except Exception as e:
                error_msg = str(e)
                logger.error(f"[{worker.name}] Error processing Student {pulse_id}: {e}", exc_info=True)
                success = False

            duration_sec = round(time.time() - start_t, 1)

            if success:
                worker.session_completed += 1
                stats = self.coordinator.get_summary_stats()
                rate = worker.get_rate()
                comb_rate = self.get_combined_rate()

                self._emit_event("STUDENT_SUCCESS", {
                    "worker_id": worker.worker_id,
                    "pulse_id": pulse_id,
                    "duration_sec": duration_sec,
                    "verified_done": stats["verified_done"],
                    "worker_completed": worker.session_completed,
                    "worker_rate": rate,
                    "combined_rate": comb_rate
                })
                logger.info(f"[{worker.name}] Student {pulse_id} completed successfully in {duration_sec}s! (Rate: {rate}/hr)")
            else:
                worker.session_failed += 1
                # Release claim back to PENDING or mark FAILED
                self.coordinator.release_claim(pulse_id, worker.worker_id, error_msg)

                self._emit_event("STUDENT_FAILED", {
                    "worker_id": worker.worker_id,
                    "pulse_id": pulse_id,
                    "duration_sec": duration_sec,
                    "error": error_msg,
                    "worker_failed": worker.session_failed
                })
                logger.warning(f"[{worker.name}] Student {pulse_id} failed after {duration_sec}s. Error: {error_msg}")

            worker.current_student = None
            worker.current_step_num = 0
            worker.current_step_desc = "Idle"

            time.sleep(2.0)

        if worker.state not in (RunnerState.COMPLETED, RunnerState.PAUSED):
            worker.state = RunnerState.STOPPED
            self._emit_event("WORKER_STATE_CHANGED", {
                "worker_id": worker.worker_id,
                "state": worker.state
            })

        logger.info(f"[{worker.name}] Worker thread loop exited.")


# Backward compatibility alias
DualDesktopRunner = MultiDesktopRunner

