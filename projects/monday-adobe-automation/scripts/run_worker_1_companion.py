import sys
import os
import time
import signal
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# Add project root to sys.path
V2_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V2_ROOT))

from src.workflow.task_coordinator_v2 import TaskCoordinatorV2
from src.workflow.worker_engine_v2 import WorkerEngineV2
from scripts.two_worker_production_runner import run_worker_loop, BatchController

def main():
    coordinator = TaskCoordinatorV2(root_dir=V2_ROOT, db_name="v2_coordinator.db")
    
    # 10 PM IST deadline epoch
    ist_tz = ZoneInfo("Asia/Kolkata")
    dt_deadline = datetime.strptime("2026-11-19 22:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=ist_tz)
    deadline_epoch = dt_deadline.timestamp()
    
    batch_controller = BatchController(global_limit=0, deadline_epoch=deadline_epoch, coordinator=coordinator)
    
    print(f"=== LAUNCHING COMPANION WORKER_1 (Deadline: {dt_deadline.strftime('%Y-%m-%d %I:%M:%S %p IST')}) ===")
    
    def handle_sig(sig, frame):
        print(f"[worker_1] Received signal {sig}. Requesting drain...")
        coordinator.request_drain()
        
    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)
    
    run_worker_loop(
        worker_id="worker_1",
        coordinator=coordinator,
        pilot_limit=0,
        mock_writes=False,
        offline_mode=False,
        target_pulse_id=None,
        batch_controller=batch_controller
    )
    print("=== WORKER_1 LOOP FINISHED SAFELY ===")

if __name__ == "__main__":
    main()

