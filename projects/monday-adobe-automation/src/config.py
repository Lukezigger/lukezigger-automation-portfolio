"""Configuration management for LukeZigger Adobe Automation Agent."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class AppConfig:
    """Application configuration options."""
    environment: str = "production"
    monday_board_url: str = "https://your-org.monday.com/boards/<BOARD_ID>"
    monday_group: str = "SET 247"
    adobe_template_url: str = "https://express.adobe.com/design/template/urn:aaid:sc:VA6C2:<TEMPLATE_ID>?width=1080&height=1350&unit=px&format=jpg&category=design"
    original_document_id: str = "00000000-0000-0000-0000-000000000000"
    original_document_url: str = "https://express.adobe.com/id/urn:aaid:sc:AP:<DOCUMENT_ID>?category=text"
    google_form_url: str = "https://docs.google.com/forms/d/e/<GOOGLE_FORM_ID>/viewform?pli=1"
    workbook_path: str = "Prompt Excel - Team Client.xlsx"
    participant_name: str = "Operator Name"  # exact form option per assignment (operator display name)
    spoc_group: str = "Group 7"
    daily_target: int = 220
    pilot_mode: bool = True
    login_only_mode: bool = False
    require_form_approval: bool = True
    require_monday_approval: bool = True
    require_monday_link: bool = True
    monday_link_column: str = "Activity Link"
    browser_headless: bool = False
    chrome_path: str = ""
    browser_user_data_dir: str = "./browser_profile"
    database_path: str = "./data/agent_tasks.db"
    rate_limit_delay_seconds: float = 3.0
    action_timeout_ms: int = 60000
    max_retries: int = 2

    def __post_init__(self):
        if not self.chrome_path or not Path(self.chrome_path).exists():
            try:
                from src.platform import get_platform_adapter
                discovered = get_platform_adapter().discover_chrome()
                if discovered:
                    self.chrome_path = discovered
                elif not self.chrome_path:
                    self.chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
            except Exception:
                pass

    @property
    def login_timeout_sec(self) -> int:
        """Helper property for login timeout in seconds based on action_timeout_ms."""
        return max(30, int(self.action_timeout_ms / 1000))

    @property
    def editor_timeout_sec(self) -> int:
        """Helper property for editor timeout in seconds based on action_timeout_ms."""
        return max(30, int(self.action_timeout_ms / 1000))

    @classmethod
    def load(cls, config_path: Optional[str] = None) -> "AppConfig":
        """Load configuration from JSON file or fall back to defaults."""
        search_paths = []
        if config_path:
            search_paths.append(Path(config_path))
        search_paths.extend([
            Path("config.json"),
            Path("config.example.json")
        ])

        for path in search_paths:
            if path.exists():
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    # Filter keys to match AppConfig fields
                    valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
                    filtered_data = {k: v for k, v in data.items() if k in valid_keys}
                    return cls(**filtered_data)
                except Exception as err:
                    print(f"Warning: Failed to load config from {path}: {err}. Using defaults.")

        return cls()

    def save(self, config_path: str = "config.json") -> None:
        """Save current configuration to JSON file."""
        data = {k: getattr(self, k) for k in self.__dataclass_fields__}
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

