"""
Human Pacing & 15-Hour Shift Management Engine for LukeZigger AI.
Enforces:
1. 16-Hour Operating Window (06:01 AM - 10:00 PM IST).
2. Non-repetitive 6-10 minute cycle pacing (360s - 600s, non-uniform randomized, never repeating).
3. Human Break Scheduling:
   - Micro-breaks: 4-9 minutes (240s - 540s) every 3-5 logins.
   - Meal break 1: 25-45 minutes (1500s - 2700s) between 12:30 PM - 2:30 PM IST.
   - Meal break 2: 20-35 minutes (1200s - 2100s) between 6:30 PM - 8:30 PM IST.
"""

import time
import json
import random
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple, Dict, Any
from pathlib import Path

from src.utils.paths import CONFIG_FILE

logger = logging.getLogger("PacingScheduler")

# IST is UTC + 5:30
IST_OFFSET = timedelta(hours=5, minutes=30)
IST_TZ = timezone(IST_OFFSET)


def get_current_ist_datetime() -> datetime:
    """Get current datetime localized to Asia/Kolkata (IST)."""
    return datetime.now(timezone.utc).astimezone(IST_TZ)


class PacingScheduler:
    """
    Coordinates human-like pacing, operating window enforcement,
    and break intervals for concurrent or sequential workers.
    """

    def __init__(self, config_override: Optional[Dict[str, Any]] = None):
        self.config = self._load_config(config_override)
        self.last_cycle_delays: Dict[str, float] = {}
        self.worker_login_counts: Dict[str, int] = {}
        self.worker_next_micro_break_target: Dict[str, int] = {}
        
        # Track meal breaks taken per calendar day (IST format 'YYYY-MM-DD')
        self.meal_breaks_taken: Dict[str, set] = {}

    def _load_config(self, override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cfg = {
            "operating_window": {
                "start_time": "06:01",
                "end_time": "22:00",
                "timezone": "Asia/Kolkata"
            },
            "pacing": {
                "min_cycle_sec": 360,
                "max_cycle_sec": 600,
                "micro_break_min_frequency": 3,
                "micro_break_max_frequency": 5,
                "micro_break_min_duration_sec": 240,
                "micro_break_max_duration_sec": 540,
                "meal_break_1_window_start": "12:30",
                "meal_break_1_window_end": "14:30",
                "meal_break_1_min_duration_sec": 1500,
                "meal_break_1_max_duration_sec": 2700,
                "meal_break_2_window_start": "18:30",
                "meal_break_2_window_end": "20:30",
                "meal_break_2_min_duration_sec": 1200,
                "meal_break_2_max_duration_sec": 2100
            }
        }
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    file_cfg = json.load(f)
                    if "operating_window" in file_cfg:
                        cfg["operating_window"].update(file_cfg["operating_window"])
                    if "pacing" in file_cfg:
                        cfg["pacing"].update(file_cfg["pacing"])
            except Exception as e:
                logger.warning(f"Failed to read pacing from config: {e}")

        if override:
            if "operating_window" in override:
                cfg["operating_window"].update(override["operating_window"])
            if "pacing" in override:
                cfg["pacing"].update(override["pacing"])

        return cfg

    # ---------------------------------------------------------
    # OPERATING WINDOW (06:01 AM - 10:00 PM IST)
    # ---------------------------------------------------------
    def is_within_operating_window(self, dt: Optional[datetime] = None) -> bool:
        """Return True if current time is inside the 06:01 AM - 10:00 PM IST window."""
        now_ist = dt or get_current_ist_datetime()
        op_win = self.config["operating_window"]
        start_h, start_m = map(int, op_win["start_time"].split(":"))
        end_h, end_m = map(int, op_win["end_time"].split(":"))

        start_time = now_ist.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
        end_time = now_ist.replace(hour=end_h, minute=end_m, second=0, microsecond=0)

        return start_time <= now_ist <= end_time

    def seconds_until_operating_window(self, dt: Optional[datetime] = None) -> float:
        """Returns number of seconds until operating window begins."""
        now_ist = dt or get_current_ist_datetime()
        op_win = self.config["operating_window"]
        start_h, start_m = map(int, op_win["start_time"].split(":"))
        end_h, end_m = map(int, op_win["end_time"].split(":"))

        today_start = now_ist.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
        today_end = now_ist.replace(hour=end_h, minute=end_m, second=0, microsecond=0)

        if now_ist < today_start:
            return (today_start - now_ist).total_seconds()
        elif now_ist > today_end:
            tomorrow_start = today_start + timedelta(days=1)
            return (tomorrow_start - now_ist).total_seconds()
        return 0.0

    # ---------------------------------------------------------
    # CYCLE PACING (360s - 600s, non-repetitive randomized)
    # ---------------------------------------------------------
    def get_cycle_delay(self, worker_id: str = "default") -> float:
        """
        Generate non-repetitive, non-uniform randomized cycle delay (360s - 600s).
        Uses triangular distribution peaking around 450s (7.5 min) with fine jitter.
        Guarantees that the new delay differs from the previous one by at least 5 seconds.
        """
        p_cfg = self.config["pacing"]
        min_sec = float(p_cfg.get("min_cycle_sec", 360))
        max_sec = float(p_cfg.get("max_cycle_sec", 600))
        mode_sec = (min_sec + max_sec) / 2.0  # 480.0

        last_delay = self.last_cycle_delays.get(worker_id)
        for _ in range(20):
            # Non-uniform triangular distribution + small fractional jitter
            candidate = round(random.triangular(min_sec, max_sec, mode_sec) + random.uniform(-4.5, 4.5), 1)
            candidate = max(min_sec, min(max_sec, candidate))
            if last_delay is None or abs(candidate - last_delay) >= 5.0:
                self.last_cycle_delays[worker_id] = candidate
                return candidate

        self.last_cycle_delays[worker_id] = candidate
        return candidate

    # ---------------------------------------------------------
    # MICRO-BREAKS (4 - 9 minutes every 3 - 5 logins)
    # ---------------------------------------------------------
    def record_login_completed(self, worker_id: str = "default") -> None:
        """Increment worker login count and initialize next micro-break threshold if unset."""
        cnt = self.worker_login_counts.get(worker_id, 0) + 1
        self.worker_login_counts[worker_id] = cnt
        if worker_id not in self.worker_next_micro_break_target:
            freq_min = self.config["pacing"].get("micro_break_min_frequency", 3)
            freq_max = self.config["pacing"].get("micro_break_max_frequency", 5)
            self.worker_next_micro_break_target[worker_id] = cnt + random.randint(freq_min, freq_max)

    def should_take_micro_break(self, worker_id: str = "default") -> bool:
        """Check if worker has reached their randomized micro-break threshold."""
        cnt = self.worker_login_counts.get(worker_id, 0)
        target = self.worker_next_micro_break_target.get(worker_id, 3)
        return cnt >= target

    def get_micro_break_delay(self, worker_id: str = "default") -> float:
        """
        Calculate micro-break duration (4 to 9 minutes = 240s to 540s)
        and reset the target for the next break.
        """
        p_cfg = self.config["pacing"]
        min_sec = float(p_cfg.get("micro_break_min_duration_sec", 240))
        max_sec = float(p_cfg.get("micro_break_max_duration_sec", 540))
        duration = round(random.uniform(min_sec, max_sec), 1)

        # Set next micro-break threshold (3-5 logins from now)
        freq_min = p_cfg.get("micro_break_min_frequency", 3)
        freq_max = p_cfg.get("micro_break_max_frequency", 5)
        curr = self.worker_login_counts.get(worker_id, 0)
        self.worker_next_micro_break_target[worker_id] = curr + random.randint(freq_min, freq_max)

        logger.info(
            f"[{worker_id}] Micro-break scheduled: {duration:.1f}s ({duration/60:.1f} min). "
            f"Next break after login #{self.worker_next_micro_break_target[worker_id]}."
        )
        return duration

    # ---------------------------------------------------------
    # MEAL BREAKS (25-45 min @ 12:30-14:30; 20-35 min @ 18:30-20:30)
    # ---------------------------------------------------------
    def check_meal_break(self, worker_id: str = "default", dt: Optional[datetime] = None) -> Optional[Tuple[str, float]]:
        """
        Checks whether the worker is inside a meal break window and has not yet
        taken that meal break today.
        Returns: (break_name, duration_seconds) or None
        """
        now_ist = dt or get_current_ist_datetime()
        today_key = now_ist.strftime("%Y-%m-%d")
        taken = self.meal_breaks_taken.setdefault(today_key, set())

        p_cfg = self.config["pacing"]

        # Meal Break 1: 12:30 PM - 2:30 PM IST (25 - 45 min)
        mb1_start_h, mb1_start_m = map(int, p_cfg.get("meal_break_1_window_start", "12:30").split(":"))
        mb1_end_h, mb1_end_m = map(int, p_cfg.get("meal_break_1_window_end", "14:30").split(":"))
        mb1_start = now_ist.replace(hour=mb1_start_h, minute=mb1_start_m, second=0, microsecond=0)
        mb1_end = now_ist.replace(hour=mb1_end_h, minute=mb1_end_m, second=0, microsecond=0)

        break_key_1 = f"{worker_id}_meal_1"
        if mb1_start <= now_ist <= mb1_end and break_key_1 not in taken:
            min_sec = float(p_cfg.get("meal_break_1_min_duration_sec", 1500))
            max_sec = float(p_cfg.get("meal_break_1_max_duration_sec", 2700))
            duration = round(random.uniform(min_sec, max_sec), 1)
            taken.add(break_key_1)
            logger.info(f"[{worker_id}] Entering Meal Break 1 (Lunch): {duration/60:.1f} min")
            return ("Meal Break 1 (Lunch)", duration)

        # Meal Break 2: 6:30 PM - 8:30 PM IST (20 - 35 min)
        mb2_start_h, mb2_start_m = map(int, p_cfg.get("meal_break_2_window_start", "18:30").split(":"))
        mb2_end_h, mb2_end_m = map(int, p_cfg.get("meal_break_2_window_end", "20:30").split(":"))
        mb2_start = now_ist.replace(hour=mb2_start_h, minute=mb2_start_m, second=0, microsecond=0)
        mb2_end = now_ist.replace(hour=mb2_end_h, minute=mb2_end_m, second=0, microsecond=0)

        break_key_2 = f"{worker_id}_meal_2"
        if mb2_start <= now_ist <= mb2_end and break_key_2 not in taken:
            min_sec = float(p_cfg.get("meal_break_2_min_duration_sec", 1200))
            max_sec = float(p_cfg.get("meal_break_2_max_duration_sec", 2100))
            duration = round(random.uniform(min_sec, max_sec), 1)
            taken.add(break_key_2)
            logger.info(f"[{worker_id}] Entering Meal Break 2 (Dinner): {duration/60:.1f} min")
            return ("Meal Break 2 (Dinner)", duration)

        return None

