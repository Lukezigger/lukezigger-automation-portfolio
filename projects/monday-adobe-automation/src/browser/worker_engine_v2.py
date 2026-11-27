"""
Re-export WorkerEngineV2 under src.browser for full backward compatibility and imports.
Includes post-login screenshot capture utility.
"""

from pathlib import Path
from src.workflow.worker_engine_v2 import (
    WorkerEngineV2,
    ProxyForwarder,
    CHROME_PATH,
    V2_ROOT,
)


def capture_post_login_screenshot(page, pulse_id: str, email: str) -> Path | None:
    """Capture post-login screenshot saved as ~/.lukezigger_studio/evidence/logins/<pulse_id>_<email>_login_ok.png."""
    try:
        logins_dir = Path.home() / ".lukezigger_studio" / "evidence" / "logins"
        logins_dir.mkdir(parents=True, exist_ok=True)
        sanitized_email = "".join(c if c.isalnum() or c in "._-" else "_" for c in str(email))
        login_ss_path = logins_dir / f"{pulse_id}_{sanitized_email}_login_ok.png"
        page.screenshot(path=str(login_ss_path))
        print(f"[LOGIN_SS] Saved post-login screenshot: {login_ss_path}")
        return login_ss_path
    except Exception as e:
        print(f"[LOGIN_SS] Warning: Could not capture post-login screenshot: {e}")
        return None


__all__ = [
    "WorkerEngineV2",
    "ProxyForwarder",
    "CHROME_PATH",
    "V2_ROOT",
    "capture_post_login_screenshot"
]
