"""
Windows Platform Adapter.
Implements Windows-specific discovery, memory probing, desktop binding,
and Win32 clipboard routines using standard library ctypes and winreg.
"""

import os
import sys
import tempfile
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional
import logging

from .base import PlatformAdapter

logger = logging.getLogger(__name__)


class WindowsAdapter(PlatformAdapter):
    """Adapter for Windows 10/11 (x64 and ARM64)."""

    @property
    def name(self) -> str:
        return "windows"

    @property
    def display_name(self) -> str:
        arch = "ARM64" if os.environ.get("PROCESSOR_ARCHITECTURE", "").lower() == "arm64" else "x64"
        return f"Windows {arch}"

    def discover_chrome(self) -> Optional[str]:
        # 1. Check registry
        try:
            import winreg
            for root_key in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(root_key, r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as key:
                        val, _ = winreg.QueryValueEx(key, "")
                        if val and os.path.isfile(val):
                            return val
                except OSError:
                    pass
        except Exception:
            pass

        # 2. Check well-known disk locations
        candidates = [
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
        ]
        for path in candidates:
            if os.path.isfile(path):
                return path

        return None

    def get_data_dir(self, app_name: str = "LukeZigger-Adobe-Agent") -> Path:
        appdata = os.environ.get("APPDATA")
        if appdata:
            base = Path(appdata) / app_name
        else:
            base = Path.home() / f".{app_name.lower()}"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def get_user_data_dir(self, profile_name: str) -> Path:
        # Standardize on temporary or data directory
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
        chrome_exe = self.discover_chrome() or r"C:\Program Files\Google\Chrome\Application\chrome.exe"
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
            "--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessPrompt,BlockInsecurePrivateNetworkRequests"
        ]
        if not headless:
            args.extend([
                "--start-maximized",
                "--window-position=0,0"
            ])
        else:
            args.extend([
                "--headless=new",
                "--window-size=1920,1080"
            ])
        args.append(initial_url)
        return args

    def get_clipboard_text(self) -> str:
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            user32.OpenClipboard.argtypes = [ctypes.c_void_p]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.GetClipboardData.argtypes = [ctypes.c_uint]
            user32.GetClipboardData.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            user32.CloseClipboard.argtypes = []

            text = ""
            if user32.OpenClipboard(None):
                h_mem = user32.GetClipboardData(13)  # CF_UNICODETEXT
                if h_mem:
                    ptr = kernel32.GlobalLock(h_mem)
                    if ptr:
                        text = ctypes.wstring_at(ptr)
                        kernel32.GlobalUnlock(h_mem)
                user32.CloseClipboard()
            return text
        except Exception as e:
            logger.debug(f"Windows get_clipboard_text error: {e}")
            return ""

    def set_clipboard_text(self, text: str) -> bool:
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002
            GMEM_ZEROINIT = 0x0040

            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.restype = wintypes.BOOL

            user32.OpenClipboard.argtypes = [ctypes.c_void_p]
            user32.OpenClipboard.restype = wintypes.BOOL
            user32.EmptyClipboard.restype = wintypes.BOOL
            user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
            user32.SetClipboardData.restype = ctypes.c_void_p
            user32.CloseClipboard.restype = wintypes.BOOL

            if not user32.OpenClipboard(None):
                return False

            user32.EmptyClipboard()
            encoded = text.encode("utf-16le") + b"\x00\x00"
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(encoded))
            if not h_mem:
                user32.CloseClipboard()
                return False

            p_mem = kernel32.GlobalLock(h_mem)
            ctypes.memmove(p_mem, encoded, len(encoded))
            kernel32.GlobalUnlock(h_mem)

            user32.SetClipboardData(CF_UNICODETEXT, h_mem)
            user32.CloseClipboard()
            return True
        except Exception as e:
            logger.debug(f"Windows set_clipboard_text error: {e}")
            return False

    def probe_hardware(self) -> Dict[str, Any]:
        if self._cached_hardware is not None:
            return self._cached_hardware

        cpu_count = os.cpu_count() or 2
        total_ram_gb = 4.0
        free_ram_gb = 1.0

        try:
            import ctypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_ram_gb = round(stat.ullTotalPhys / (1024 ** 3), 2)
                free_ram_gb = round(stat.ullAvailPhys / (1024 ** 3), 2)
        except Exception as e:
            logger.debug(f"Memory probe fallback: {e}")

        arch = "ARM64" if os.environ.get("PROCESSOR_ARCHITECTURE", "").lower() == "arm64" else "x64"

        # Safe concurrency policy:
        # On <= 4.5 GB RAM, strictly 1 worker.
        # On 8-12 GB RAM, 2 workers.
        # On >= 16 GB RAM, 3 workers.
        if total_ram_gb <= 4.5:
            recommended_workers = 1
        elif total_ram_gb < 14.0:
            recommended_workers = 2
        else:
            recommended_workers = 3

        self._cached_hardware = {
            "platform": "windows",
            "arch": arch,
            "cpu_count": cpu_count,
            "total_ram_gb": total_ram_gb,
            "free_ram_gb": free_ram_gb,
            "is_apple_silicon": False,
            "recommended_workers": recommended_workers
        }
        return self._cached_hardware

    def attach_interactive_desktop(self) -> None:
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if hdesk:
                user32.SetThreadDesktop(hdesk)
        except Exception as e:
            logger.debug(f"Desktop association note: {e}")

    def open_folder(self, path: Path) -> bool:
        try:
            os.startfile(str(path))
            return True
        except Exception:
            try:
                subprocess.Popen(["explorer", str(path)])
                return True
            except Exception as e:
                logger.warning(f"Failed to open folder {path}: {e}")
                return False

