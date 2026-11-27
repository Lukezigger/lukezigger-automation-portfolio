"""
LUKEZIGGER AI — PRODUCTION RUNNER MUTEX (V1 vs V2 MUTUAL EXCLUSION)
Enforces file-lock backed mutual exclusion preventing V1 and V2 runners
from ever executing simultaneously.
"""

import os
import fcntl
import logging
from pathlib import Path

logger = logging.getLogger("RunnerMutex")

class ProductionRunnerMutex:
    def __init__(self, lock_path: Path):
        self.lock_path = Path(lock_path)
        self.lock_file = None

    def acquire(self, runner_name: str) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.lock_file = open(self.lock_path, "a+")
            fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.lock_file.seek(0)
            self.lock_file.truncate()
            self.lock_file.write(f"RUNNER={runner_name}\nPID={os.getpid()}\n")
            self.lock_file.flush()
            logger.info(f"Acquired production runner mutex for {runner_name} (PID: {os.getpid()})")
            return True
        except (IOError, BlockingIOError):
            logger.error(f"Cannot acquire production runner mutex: Another runner instance is currently active!")
            if self.lock_file:
                try:
                    self.lock_file.close()
                except Exception:
                    pass
                self.lock_file = None
            return False

    def is_locked(self) -> bool:
        if not self.lock_path.exists():
            return False
        try:
            with open(self.lock_path, "a+") as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            return False
        except (IOError, BlockingIOError):
            return True

    def release(self):
        if self.lock_file:
            try:
                fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_UN)
                self.lock_file.close()
            except Exception:
                pass
            finally:
                self.lock_file = None
                pass
            self.lock_file = None
            if self.lock_path.exists():
                try:
                    self.lock_path.unlink()
                except Exception:
                    pass
            logger.info("Released production runner mutex.")
