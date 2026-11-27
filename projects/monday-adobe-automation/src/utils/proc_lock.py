"""
Cross-platform process lock using atomic directory creation.
Guarantees mutex across Worker 1, Worker 2, and Monday session across macOS and Windows.
"""

import os
import time
import errno
import logging
from pathlib import Path

logger = logging.getLogger("CrossProcessLock")


class CrossProcessLock:
    """Atomic mutex using filesystem directory lock. Works identically on macOS & Windows."""
    def __init__(self, lock_dir: Path, timeout_sec: float = 30.0, stale_sec: float = 120.0):
        self.lock_dir = Path(lock_dir)
        self.timeout_sec = timeout_sec
        self.stale_sec = stale_sec
        self.acquired = False

    def acquire(self) -> bool:
        t0 = time.time()
        while time.time() - t0 < self.timeout_sec:
            try:
                os.mkdir(str(self.lock_dir))
                self.acquired = True
                # Record acquisition timestamp
                ts_file = self.lock_dir / "ts.txt"
                try:
                    ts_file.write_text(str(time.time()), encoding="utf-8")
                except Exception:
                    pass
                return True
            except OSError as e:
                if e.errno == errno.EEXIST:
                    # Check for stale lock
                    try:
                        ts_file = self.lock_dir / "ts.txt"
                        if ts_file.exists():
                            mtime = float(ts_file.read_text(encoding="utf-8").strip())
                            if time.time() - mtime > self.stale_sec:
                                logger.warning(f"Removing stale lock at {self.lock_dir}")
                                self.release_force()
                                continue
                    except Exception:
                        pass
                    time.sleep(0.2)
                else:
                    raise
        raise TimeoutError(f"Could not acquire cross-process lock {self.lock_dir} within {self.timeout_sec}s")

    def release(self) -> None:
        if self.acquired:
            self.release_force()
            self.acquired = False

    def release_force(self) -> None:
        try:
            ts_file = self.lock_dir / "ts.txt"
            if ts_file.exists():
                ts_file.unlink()
        except Exception:
            pass
        try:
            os.rmdir(str(self.lock_dir))
        except Exception:
            pass

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()

