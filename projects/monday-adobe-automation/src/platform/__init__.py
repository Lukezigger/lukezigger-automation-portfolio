"""
Platform Abstraction Layer Factory.
Returns the appropriate PlatformAdapter instance for the current runtime OS.
"""

import platform
from .base import PlatformAdapter

_current_adapter: PlatformAdapter = None


def get_platform_adapter() -> PlatformAdapter:
    """Return singleton platform adapter for the current operating system."""
    global _current_adapter
    if _current_adapter is None:
        sys_name = platform.system()
        if sys_name == "Windows":
            from .windows import WindowsAdapter
            _current_adapter = WindowsAdapter()
        elif sys_name == "Darwin":
            from .macos import MacOSAdapter
            _current_adapter = MacOSAdapter()
        else:
            from .linux import LinuxAdapter
            _current_adapter = LinuxAdapter()
    return _current_adapter


__all__ = ["PlatformAdapter", "get_platform_adapter"]

