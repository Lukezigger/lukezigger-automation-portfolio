"""Wires the workflow to the real browser manager, Adobe sign-in and monday.com discovery.

Used only by scripts/supervised_test_run.py, against TEST resources. Production
use stays blocked by release/readiness.py and the orchestrator interlock.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

from .adobe_editor import Approver, template_id_from_url
from .runner import StudentTask, StudentTaskRunner, WorkflowConfig
from .state import StepStore
from .ui_contract import UiContract

# Live production resources. A test run must NEVER point at these.
PRODUCTION_MARKERS = (
    "your-org.monday.com/boards/<BOARD_ID>",
    "<GOOGLE_FORM_ID>",
    "00000000-0000-0000-0000-000000000000",
)
PRODUCTION_BOARD_IDS = {"<BOARD_ID>"}

# Approved test-resource allowlist criteria (Finding F-04):
APPROVED_TEST_BOARD_HOST_PATTERNS = (
    re.compile(r"^(?:[a-zA-Z0-9-]+\.)*lz-test\.monday\.com$", re.I),
    re.compile(r"^(?:[a-zA-Z0-9-]+\.)*test(?:ing)?\.monday\.com$", re.I),
    re.compile(r"^(?:localhost|127\.0\.0\.1)$", re.I),
)
APPROVED_TEST_BOARD_IDS: set[str] = set()

APPROVED_TEST_FORM_HOSTS = ("docs.google.com", "localhost", "127.0.0.1")
APPROVED_TEST_FORM_IDS: set[str] = set()

APPROVED_TEMPLATE_IDS = {
    "<TEMPLATE_ID>",
}

_LOCAL_HOSTS = {"localhost", "127.0.0.1"}
_MONDAY_BOARD_PATH_RE = re.compile(r"^/boards/(\d+)(?:/.*)?$")
_GOOGLE_FORM_PATH_RE = re.compile(r"^/forms/d/(?:e/)?([A-Za-z0-9_-]+)/(?:viewform|formResponse)/?$", re.I)


def _unquote_recursive(value: str, rounds: int = 3) -> str:
    cur = value
    for _ in range(rounds):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _validate_url_base(raw_url: str, label: str):
    p = urlparse(raw_url)
    if p.username is not None or p.password is not None:
        raise SystemExit(f"REFUSED: {label} URL must not contain userinfo credentials")
    host = (p.hostname or "").lower()
    is_local = host in _LOCAL_HOSTS
    if not host:
        raise SystemExit(f"REFUSED: {label} URL has no hostname: {raw_url!r}")
    if is_local:
        if p.scheme not in ("http", "https"):
            raise SystemExit(f"REFUSED: local {label} URL must use http/https: {raw_url!r}")
    elif p.scheme != "https":
        raise SystemExit(f"REFUSED: remote {label} URL must use https: {raw_url!r}")
    return p, host, is_local


def assert_url_has_no_production_markers(url: str) -> None:
    """Refuse if a single URL points at known live production documents, boards, or forms."""
    decoded = _unquote_recursive(url).lower()
    hits = [m for m in PRODUCTION_MARKERS if m.lower() in decoded]
    if hits:
        raise SystemExit(f"REFUSED: URL points at production resources: {hits}")
    p = urlparse(url)
    m_board = _MONDAY_BOARD_PATH_RE.fullmatch(p.path or "")
    if m_board and m_board.group(1) in PRODUCTION_BOARD_IDS:
        raise SystemExit(f"REFUSED: URL points at production monday board {m_board.group(1)}")


def assert_test_environment(config_path_or_dict: str | Path | dict) -> dict:
    """Strictly validates that configuration specifies approved test-environment resources only."""
    if isinstance(config_path_or_dict, (str, Path)):
        raw = json.loads(Path(config_path_or_dict).read_text(encoding="utf-8"))
    else:
        raw = config_path_or_dict

    if raw.get("environment") != "test":
        raise SystemExit('REFUSED: config must contain "environment": "test"')

    blob = _unquote_recursive(json.dumps(raw)).lower()
    hits = [m for m in PRODUCTION_MARKERS if m.lower() in blob]
    if hits:
        raise SystemExit(f"REFUSED: config points at production resources: {hits}")

    for key in ("monday_board_url", "google_form_url", "adobe_template_url"):
        val = (raw.get(key) or "").strip()
        if not val:
            raise SystemExit(f"REFUSED: test config needs its own {key}")

    # Allowlist validation 1: monday.com board (scheme, no userinfo, host allowlist, exact board ID)
    board_url = raw["monday_board_url"].strip()
    p_board, board_host, board_local = _validate_url_base(board_url, "monday.com board")
    if not any(pat.match(board_host) for pat in APPROVED_TEST_BOARD_HOST_PATTERNS):
        raise SystemExit(f"REFUSED: unapproved monday.com board host: {board_host!r}. Must match approved test allowlist.")
    m_board = _MONDAY_BOARD_PATH_RE.fullmatch(p_board.path or "")
    if m_board and m_board.group(1) in PRODUCTION_BOARD_IDS:
        raise SystemExit("REFUSED: production monday.com board ID forbidden in test mode")
    if not board_local:
        if not m_board:
            raise SystemExit(f"REFUSED: unapproved monday.com board path: {p_board.path!r}")
        board_id = m_board.group(1)
        if board_id not in APPROVED_TEST_BOARD_IDS:
            raise SystemExit(
                f"REFUSED: monday.com test board ID {board_id!r} is not in APPROVED_TEST_BOARD_IDS"
            )

    # Allowlist validation 2: Google Form (strict path extraction + exact allowlist only)
    form_url = raw["google_form_url"].strip()
    p_form, form_host, form_local = _validate_url_base(form_url, "Google Form")
    if form_host not in APPROVED_TEST_FORM_HOSTS:
        raise SystemExit(f"REFUSED: unapproved Google Form host: {form_host!r}")
    if not form_local:
        m_form = _GOOGLE_FORM_PATH_RE.fullmatch(p_form.path or "")
        if not m_form:
            raise SystemExit(f"REFUSED: Google Form URL path is not a recognized form URL: {p_form.path!r}")
        form_id = m_form.group(1)
        if form_id not in APPROVED_TEST_FORM_IDS:
            raise SystemExit(
                f"REFUSED: Google Form ID {form_id!r} is not in APPROVED_TEST_FORM_IDS"
            )

    # Allowlist validation 3: Adobe template URL
    tmpl_url = raw["adobe_template_url"].strip()
    _, tmpl_host, tmpl_local = _validate_url_base(tmpl_url, "Adobe template")
    if not tmpl_local and tmpl_host != "express.adobe.com":
        raise SystemExit(f"REFUSED: unapproved Adobe template host: {tmpl_host!r}")
    tmpl_id = template_id_from_url(tmpl_url)
    if not tmpl_id or tmpl_id not in APPROVED_TEMPLATE_IDS:
        raise SystemExit(f"REFUSED: unapproved Adobe template ID: {tmpl_id!r}")

    return raw


def assert_unified_resource_authorization(config_dict: dict) -> None:
    """Unified gate invoked by CLI, GUI, and runners to enforce environment boundary."""
    env = config_dict.get("environment", "production")
    if env == "test":
        assert_test_environment(config_dict)
    elif env == "production":
        # Production execution remains strictly interlocked pending independent authorization
        raise RuntimeError("R4_RELEASE_INTERLOCK: production execution disabled")
    else:
        raise SystemExit(f"REFUSED: unrecognized environment setting: {env!r}")


def legacy_login(page, email, password, template_url):
    """Existing, working Adobe sign-in (src/browser/adobe.py handle_login)."""
    from src.browser.adobe import AdobeExpressClient
    client = AdobeExpressClient(page, template_url)
    client.navigate_to_template()
    if not client.handle_login(email=email, password=password):
        from .errors import IdentityMismatch
        raise IdentityMismatch("Adobe sign-in did not complete")


def console_approver(action: str, details: dict) -> bool:
    print("\n" + "=" * 70)
    print(f"APPROVAL NEEDED: {action}")
    for k, v in details.items():
        print(f"  {k}: {v}")
    print("Type APPROVE to allow this one action; anything else refuses.")
    return input("> ").strip() == "APPROVE"


def build_runner(app_cfg, mgr, *, approve: Approver, ui: UiContract | None = None,
                 config_dict: dict | None = None) -> StudentTaskRunner:
    auth_cfg = config_dict if config_dict is not None else {
        "environment": getattr(app_cfg, "environment", "production"),
        "monday_board_url": app_cfg.monday_board_url,
        "google_form_url": app_cfg.google_form_url,
        "adobe_template_url": app_cfg.adobe_template_url,
    }
    assert_unified_resource_authorization(auth_cfg)

    from src.db import DatabaseManager
    db = DatabaseManager(app_cfg.database_path)
    wf = WorkflowConfig(
        template_url=app_cfg.adobe_template_url,
        form_url=app_cfg.google_form_url,
        board_group=getattr(app_cfg, "monday_group", "SET 247"),
        form_group=app_cfg.spoc_group,
        participant_name=app_cfg.participant_name,
        require_monday_link=bool(getattr(app_cfg, "require_monday_link", True)),
        monday_link_column=str(getattr(app_cfg, "monday_link_column", "Activity Link")),
        daily_limit=min(max(1, int(getattr(app_cfg, "daily_target", 300))), 300),
    )

    def isolated():
        return mgr.create_isolated_adobe_context(f"wf-{id(object())}")

    def form_page():
        ctx = mgr.browser.new_context()
        return ctx, ctx.new_page()

    return StudentTaskRunner(
        db=db, store=StepStore(app_cfg.database_path), ui=ui or UiContract.load(enforce=True),
        cfg=wf, new_isolated_context=isolated, login=legacy_login, anon_browser=mgr.browser,
        new_form_page=form_page, monday_page=mgr.monday_page, approve=approve)


def task_from_discovery(row: dict, prompt: dict) -> StudentTask:
    return StudentTask(pulse_id=str(row["monday_task_id"]), group=row.get("spoc_group", ""),
                       email=row["adobe_email"], password=row["adobe_password"],
                       prompt=prompt["image_prompt"], message=prompt["message_text"],
                       keyword=prompt["icon_keyword"], prompt_id=prompt.get("id"))
