"""
Linux Platform Adapter.
Implements Linux discovery, /proc/meminfo parsing, xclip/wl-paste clipboard routines.
"""

import os
import shutil
import tempfile
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional
import logging

from .base import PlatformAdapter

logger = logging.getLogger(__name__)


class LinuxAdapter(PlatformAdapter):
    """Adapter for Linux desktops."""

    @property
    def name(self) -> str:
        return "linux"

    @property
    def display_name(self) -> str:
        return "Linux x86_64"

    def discover_chrome(self) -> Optional[str]:
        for bin_name in ("google-chrome-stable", "google-chrome", "chromium-browser", "chromium"):
            p = shutil.which(bin_name)
            if p:
                return p
        return None

    def get_data_dir(self, app_name: str = "LukeZigger-Adobe-Agent") -> Path:
        base = Path.home() / ".config" / app_name
        base.mkdir(parents=True, exist_ok=True)
        return base

    def get_user_data_dir(self, profile_name: str) -> Path:
        p = Path(tempfile.gettempdir()) / profile_name
        p.mkdir(parents=True, exist_ok=True)
        return p

    def get_chrome_launch_args(
        self,
        port: int,
        profile_dir: Path,
        initial_url: str = "about:blank",
        headless: bool = False
    ) -> List[str]:
        chrome_exe = self.discover_chrome() or "google-chrome"
        args = [
            chrome_exe,
            f"--user-data-dir={profile_dir}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-blink-features=AutomationControlled",
            "--disable-default-apps",
            "--disable-extensions",
            "--disable-sync",
            "--disable-translate",
            "--metrics-recording-only",
            "--mute-audio",
            "--window-size=1920,1080",
            "--window-position=0,0"
        ]
        if headless:
            args.append("--headless=new")
        args.append(initial_url)
        return args

    def get_clipboard_text(self) -> str:
        for tool in (["wl-paste"], ["xclip", "-selection", "clipboard", "-o"]):
            if shutil.which(tool[0]):
                try:
                    res = subprocess.run(tool, capture_output=True, text=True, check=False, timeout=1)
                    return res.stdout
                except Exception:
                    pass
        return ""

    def set_clipboard_text(self, text: str) -> bool:
        for tool in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
            if shutil.which(tool[0]):
                try:
                    p = subprocess.Popen(tool, stdin=subprocess.PIPE)
                    p.communicate(text.encode("utf-8"), timeout=1)
                    return p.returncode == 0
                except Exception:
                    pass
        return False

    def probe_hardware(self) -> Dict[str, Any]:
        if self._cached_hardware is not None:
            return self._cached_hardware

        cpu_count = os.cpu_count() or 2
        total_ram_gb = 4.0
        free_ram_gb = 1.0

        try:
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        total_ram_gb = round(int(line.split()[1]) / (1024 ** 2), 2)
                    elif line.startswith("MemAvailable:"):
                        free_ram_gb = round(int(line.split()[1]) / (1024 ** 2), 2)
        except Exception:
            pass

        self._cached_hardware = {
            "platform": "linux",
            "arch": "x86_64",
            "cpu_count": cpu_count,
            "total_ram_gb": total_ram_gb,
            "free_ram_gb": free_ram_gb,
            "is_apple_silicon": False,
            "recommended_workers": 1 if total_ram_gb <= 4.5 else 2
        }
        return self._cached_hardware

    def attach_interactive_desktop(self) -> None:
        pass

    def open_folder(self, path: Path) -> bool:
        try:
            subprocess.Popen(["xdg-open", str(path)])
            return True
        except Exception:
            return False

