"""
LukeZigger AI Desktop Operator Dashboard
Module alias for app_launcher.py
"""
import sys
from pathlib import Path

# Ensure root is in sys.path
APP_ROOT = Path(__file__).resolve().parent.parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from app_launcher import OperatorDashboardApp, main

if __name__ == "__main__":
    main()
