#!/usr/bin/env python3
"""
LukeZigger AI Studio — Dual Worker Concurrent Production Launcher
Launches Worker 1 (CDP 9241) and Worker 2 (CDP 9242) concurrently in visible mode.
Streams real-time logs from both workers.
"""

import os
import sys
import time
import signal
import subprocess
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = REPO_ROOT / ".venv_mac" / "bin" / "python"
RUNNER_SCRIPT = REPO_ROOT / "scripts" / "master_production_runner_set378.py"

procs = {}

def stream_logs(worker_id: str, proc: subprocess.Popen):
    for line in iter(proc.stdout.readline, ''):
        if line:
            print(f"[{worker_id.upper()}] {line.rstrip()}", flush=True)

def signal_handler(sig, frame):
    print("\n[SUPERVISOR] Termination signal received. Stopping both workers...", flush=True)
    for wid, p in procs.items():
        if p.poll() is None:
            p.terminate()
    sys.exit(0)

def main():
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    print("=" * 80)
    print("   LUKEZIGGER AI STUDIO — DUAL WORKER CONCURRENT LIVE LAUNCH   ")
    print("=" * 80)
    print(f"Worker 1: CDP Port 9241 | Visible Headed Chromium")
    print(f"Worker 2: CDP Port 9242 | Visible Headed Chromium")
    print(f"Monday.com: Port 9240 (CrossProcessLock Synchronized)")
    print("=" * 80)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)

    # Launch Worker 1
    cmd1 = [str(VENV_PYTHON), str(RUNNER_SCRIPT), "--worker-id", "worker_1", "--skip-breaks"]
    p1 = subprocess.Popen(
        cmd1,
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1
    )
    procs["worker_1"] = p1
    t1 = threading.Thread(target=stream_logs, args=("worker_1", p1), daemon=True)
    t1.start()
    print("[SUPERVISOR] Spawned Worker 1 process (PID: %d)" % p1.pid)

    # Stagger launch by 3 seconds to avoid initial resource spike
    time.sleep(3.0)

    # Launch Worker 2
    cmd2 = [str(VENV_PYTHON), str(RUNNER_SCRIPT), "--worker-id", "worker_2", "--skip-breaks"]
    p2 = subprocess.Popen(
        cmd2,
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1
    )
    procs["worker_2"] = p2
    t2 = threading.Thread(target=stream_logs, args=("worker_2", p2), daemon=True)
    t2.start()
    print("[SUPERVISOR] Spawned Worker 2 process (PID: %d)" % p2.pid)

    # Monitor both processes
    try:
        while True:
            alive = {wid: p for wid, p in procs.items() if p.poll() is None}
            if not alive:
                print("[SUPERVISOR] All worker processes have exited.")
                break
            time.sleep(1.0)
    except KeyboardInterrupt:
        signal_handler(None, None)

if __name__ == "__main__":
    main()
