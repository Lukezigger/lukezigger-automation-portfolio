"""
Platform Abstraction Layer (PAL) - Base Interface.
Provides cross-platform contracts for OS-specific operations:
- Chrome discovery & launch arguments
- Persistent paths & profiles
- Hardware profiling & concurrency recommendation
- Clipboard operations without external dependencies
"""

from abc import ABC, abstractmethod
import os
from pathlib import Path
from typing import Dict, Any, List, Optional
import logging

logger = logging.getLogger(__name__)


class PlatformAdapter(ABC):
    """Abstract Base Class for OS-specific adapters (Windows, macOS, Linux)."""

    def __init__(self):
        self._cached_hardware = None

    @property
    @abstractmethod
    def name(self) -> str:
        """Name of the platform ('windows', 'macos', 'linux')."""
        pass

    @property
    @abstractmethod
    def display_name(self) -> str:
        """Human-readable display name with architecture."""
        pass

    @abstractmethod
    def discover_chrome(self) -> Optional[str]:
        """Locate Google Chrome executable on the system."""
        pass

    @abstractmethod
    def get_data_dir(self, app_name: str = "LukeZigger-Adobe-Agent") -> Path:
        """Get application data directory."""
        pass

    @abstractmethod
    def get_user_data_dir(self, profile_name: str) -> Path:
        """Get persistent browser profile user-data-dir."""
        pass

    @abstractmethod
    def get_chrome_launch_args(
        self,
        port: int,
        profile_dir: Path,
        initial_url: str = "about:blank",
        headless: bool = False
    ) -> List[str]:
        """Get OS-tailored Chrome command line arguments."""
        pass

    @abstractmethod
    def get_clipboard_text(self) -> str:
        """Read plain text from system clipboard."""
        pass

    @abstractmethod
    def set_clipboard_text(self, text: str) -> bool:
        """Write plain text to system clipboard."""
        pass

    @abstractmethod
    def probe_hardware(self) -> Dict[str, Any]:
        """
        Probe system hardware capabilities.
        Returns dict with:
          - cpu_count (int)
          - total_ram_gb (float)
          - free_ram_gb (float)
          - arch (str: 'arm64', 'x86_64')
          - is_apple_silicon (bool)
          - recommended_workers (int: 1 for <=4GB, 2 for 8-12GB, 3 for >=16GB)
        """
        pass

    @abstractmethod
    def attach_interactive_desktop(self) -> None:
        """Ensure thread is attached to interactive desktop (Windows WinSta0)."""
        pass

    @abstractmethod
    def open_folder(self, path: Path) -> bool:
        """Open a directory in the default system file manager (Explorer/Finder)."""
        pass

