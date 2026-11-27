"""UI contract: every Adobe / Google Form / monday.com control the workflow touches.

Selectors are written down here once, with where they came from, instead of
being scattered through the code. Each entry carries ``verified`` and
``evidence``. A live run (``enforce=True``) refuses to touch any control whose
entry is not verified with an evidence file, *before* acting on the page.

Entry shape (JSON)::

    {"by": "role", "role": "button", "name": "Share", "exact": true,
     "scope": "<other key>", "source": "video 3:17", "verified": false,
     "evidence": null}

``by`` is one of role | label | placeholder | text | css. ``name``/``text`` may
contain ``{param}`` placeholders filled at call time.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import UiContractUnverified

from src.utils.paths import get_asset_path

DEFAULT_PATH = get_asset_path("src/workflow/ui_map.json")


class UiContract:
    def __init__(self, entries: dict[str, dict[str, Any]], *, enforce: bool = True,
                 root: Path | None = None, template_layers: dict | None = None,
                 panel_titles: dict | None = None, facts_verified: bool = False):
        self.entries = entries
        self.enforce = enforce
        self.root = root or Path(__file__).resolve().parents[2]
        self.template_layers = {k: v for k, v in (template_layers or {}).items() if not k.startswith("_")}
        self.panel_titles = {k: v for k, v in (panel_titles or {}).items() if not k.startswith("_")}
        # Layer names and panel titles are facts about the live template; they
        # need the same live confirmation as selectors.
        self.facts_verified = facts_verified

    @classmethod
    def load(cls, path: Path | str = DEFAULT_PATH, *, enforce: bool = True, root: Path | None = None) -> "UiContract":
        p = Path(path)
        data = json.loads(p.read_text(encoding="utf-8"))
        return cls(data["controls"], enforce=enforce,
                   root=root,
                   template_layers=data.get("template_layers"),
                   panel_titles=data.get("panel_titles"),
                   facts_verified=bool(data.get("template_facts_verified", False)))

    # -- verification ---------------------------------------------------
    def is_verified(self, key: str) -> bool:
        e = self.entries[key]
        ev = e.get("evidence")
        return bool(e.get("verified")) and bool(ev) and (self.root / ev).is_file()

    def unverified(self) -> list[str]:
        bad = sorted(k for k in self.entries if not self.is_verified(k))
        if not self.facts_verified:
            bad.append("template_facts")
        return bad

    def layer(self, role: str) -> str:
        if self.enforce and not self.facts_verified:
            raise UiContractUnverified("template layer names not confirmed on a test account")
        return self.template_layers[role]

    def title(self, kind: str) -> str:
        if self.enforce and not self.facts_verified:
            raise UiContractUnverified("panel titles not confirmed on a test account")
        return self.panel_titles[kind]

    def require(self, *keys: str) -> None:
        missing = [k for k in keys if k not in self.entries]
        if missing:
            raise UiContractUnverified(f"unknown UI keys {missing}")
        if self.enforce:
            bad = [k for k in keys if not self.is_verified(k)]
            if bad:
                raise UiContractUnverified(
                    f"controls not confirmed on a test account: {bad}",
                    {"unverified": bad})

    def require_all(self) -> None:
        """Refuse a live run unless every control and template fact is confirmed."""
        if self.enforce:
            bad = self.unverified()
            if bad:
                raise UiContractUnverified(f"{len(bad)} UI entries not confirmed on a test account",
                                           {"unverified": bad})

    def value(self, key: str, field: str, default: Any = None) -> Any:
        return self.entries[key].get(field, default)

    def live_candidates(self, key: str) -> list[str]:
        """Return empirical Spectrum/Web-Component fallback CSS selectors for live CDP probing."""
        raw = self.entries[key].get("live_candidates") or []
        return [s for s in raw if isinstance(s, str) and s.strip()]

    # -- resolution -----------------------------------------------------
    def loc(self, page_or_scope, key: str, **params):
        """Return a Playwright locator for ``key``; checks verification first."""
        self.require(key)
        e = self.entries[key]
        target = page_or_scope
        if e.get("scope"):
            target = self.loc(page_or_scope, e["scope"], **params)
        by = e["by"]
        fmt = lambda s: s.format(**params) if isinstance(s, str) else s  # noqa: E731
        exact = e.get("exact", True)
        if by == "role":
            kwargs = {}
            if e.get("name") is not None:
                kwargs["name"] = fmt(e["name"])
                kwargs["exact"] = exact
            return target.get_by_role(e["role"], **kwargs)
        if by == "label":
            return target.get_by_label(fmt(e["text"]), exact=exact)
        if by == "placeholder":
            return target.get_by_placeholder(fmt(e["text"]), exact=exact)
        if by == "text":
            return target.get_by_text(fmt(e["text"]), exact=exact)
        if by == "css":
            return target.locator(fmt(e["value"]))
        raise UiContractUnverified(f"unsupported locator kind {by!r} for {key}")
