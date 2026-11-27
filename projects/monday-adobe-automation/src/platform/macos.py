"""
macOS Platform Adapter.
Implements Apple Silicon (M1/M2/M3/M4/M5) and Intel macOS discovery,
hardware profiling via sysctl/vm_stat, pbcopy/pbpaste clipboard routines,
and macOS-specific Chrome launch parameters.
"""

import os
import sys
import tempfile
import subprocess
import platform
from pathlib import Path
from typing import Dict, Any, List, Optional
import logging

from .base import PlatformAdapter

logger = logging.getLogger(__name__)


class MacOSAdapter(PlatformAdapter):
    """Adapter for macOS (Apple Silicon arm64 and Intel x86_64)."""

    @property
    def name(self) -> str:
        return "macos"

    @property
    def display_name(self) -> str:
        arch = platform.machine()
        if "arm" in arch.lower():
            return "macOS Apple Silicon (arm64)"
        return "macOS Intel (x86_64)"

    def discover_chrome(self) -> Optional[str]:
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            os.path.expanduser("~/Applications/Chromium.app/Contents/MacOS/Chromium"),
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        ]
        for path in candidates:
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path

        # Try mdfind as fallback
        try:
            res = subprocess.run(
                ["mdfind", "kMDItemCFBundleIdentifier == 'com.google.Chrome'"],
                capture_output=True,
                text=True,
                timeout=2
            )
            for line in res.stdout.strip().splitlines():
                if line.endswith(".app"):
                    exe = os.path.join(line, "Contents", "MacOS", "Google Chrome")
                    if os.path.isfile(exe):
                        return exe
        except Exception:
            pass

        return None

    def get_data_dir(self, app_name: str = "LukeZigger-Adobe-Agent") -> Path:
        base = Path.home() / "Library" / "Application Support" / app_name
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
        chrome_exe = self.discover_chrome() or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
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
            "--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessPrompt,BlockInsecurePrivateNetworkRequests",
            # macOS Chrome requires explicit window size and position rather than --start-maximized
            "--window-size=1920,1080",
            "--window-position=0,0"
        ]
        if headless:
            args.append("--headless=new")

        args.append(initial_url)
        return args

    def get_clipboard_text(self) -> str:
        try:
            res = subprocess.run(
                ["pbpaste"],
                capture_output=True,
                text=True,
                check=False,
                timeout=1
            )
            return res.stdout
        except Exception as e:
            logger.debug(f"macOS pbpaste error: {e}")
            return ""

    def set_clipboard_text(self, text: str) -> bool:
        try:
            p = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
            p.communicate(text.encode("utf-8"), timeout=1)
            return p.returncode == 0
        except Exception as e:
            logger.debug(f"macOS pbcopy error: {e}")
            return False

    def probe_hardware(self) -> Dict[str, Any]:
        if self._cached_hardware is not None:
            return self._cached_hardware

        cpu_count = os.cpu_count() or 4
        total_ram_gb = 16.0
        free_ram_gb = 8.0

        # Memory via sysctl
        try:
            res = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=2)
            if res.returncode == 0 and res.stdout.strip().isdigit():
                total_ram_gb = round(int(res.stdout.strip()) / (1024 ** 3), 2)
        except Exception:
            pass

        # Estimate free RAM via vm_stat
        try:
            vm = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=2)
            if vm.returncode == 0:
                pages_free = 0
                pages_inactive = 0
                for line in vm.stdout.splitlines():
                    if "Pages free:" in line:
                        pages_free = int(line.split(":")[1].strip().replace(".", ""))
                    elif "Pages inactive:" in line:
                        pages_inactive = int(line.split(":")[1].strip().replace(".", ""))
                # Each page is 4096 or 16384 bytes
                page_size = 16384 if "arm" in platform.machine().lower() else 4096
                free_ram_gb = round(((pages_free + pages_inactive) * page_size) / (1024 ** 3), 2)
        except Exception:
            free_ram_gb = round(total_ram_gb * 0.5, 2)

        arch = platform.machine().lower()
        is_apple_silicon = "arm" in arch or platform.processor().lower() == "arm"

        # Concurrency policy for Apple Silicon
        if total_ram_gb >= 15.0:
            recommended_workers = 3
        elif total_ram_gb >= 7.5:
            recommended_workers = 2
        else:
            recommended_workers = 1

        self._cached_hardware = {
            "platform": "macos",
            "arch": "arm64" if is_apple_silicon else "x86_64",
            "cpu_count": cpu_count,
            "total_ram_gb": total_ram_gb,
            "free_ram_gb": free_ram_gb,
            "is_apple_silicon": is_apple_silicon,
            "recommended_workers": recommended_workers
        }
        return self._cached_hardware

    def attach_interactive_desktop(self) -> None:
        # Not required on macOS
        pass

    def open_folder(self, path: Path) -> bool:
        try:
            subprocess.Popen(["open", str(path)])
            return True
        except Exception as e:
            logger.warning(f"Failed to open folder {path} on macOS: {e}")
            return False

