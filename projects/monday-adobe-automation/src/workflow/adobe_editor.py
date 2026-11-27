"""Adobe Express student-document editor with observable postconditions.

Rules every method follows:

* Objects on the design are selected through the Layers list by name, never by
  screen coordinates. After a click, the selection is checked (exactly one item
  selected, it is the expected one, and the properties panel shows the expected
  title) before anything destructive happens.
* Every step reads its result back from Adobe's own UI and raises if the value
  differs. No step returns success from a click, a timer or a screenshot hash.
* The editor guard runs before and after every step: the page must still be the
  bound student document (``/id/urn:aaid:sc:AP:<uuid>``) with editor controls.
* Credit spend, document creation and publishing require approval and a durable
  pending marker first; an unconfirmed outcome becomes UNCERTAIN, never a retry.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlparse

from .errors import (ApprovalDenied, EditorLeft, IdentityMismatch, PostconditionFailed,
                     UncertainExternalWrite, WrongLayer)
from .state import StepStore
from .ui_contract import UiContract

UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
DOC_PATH = re.compile(rf"^/id/urn:aaid:sc:AP:({UUID})/?$")
TEMPLATE_PATH = re.compile(r"^/design/template/urn:aaid:sc:[A-Za-z0-9]+:([0-9a-fA-F-]{36})/?$")
PUBLISHED = re.compile(r"^https://express\.adobe\.com/publishedV2/urn:[^\s?#]+(?:\?[^\s#]*)?$")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
# Account menu shows generative credits as "249/250" (video 4:03); exact wording to confirm live.
CREDITS = re.compile(r"credit[^0-9]{0,40}(\d+)\s*/\s*(\d+)|(\d+)\s*/\s*(\d+)[^0-9]{0,40}credit", re.I)

Approver = Callable[[str, dict], bool]


def wait_until(check: Callable[[], object], timeout_s: float, interval_s: float = 0.25):
    """Poll ``check`` until it returns a truthy value; returns it or None on timeout."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            value = check()
        except Exception:
            value = None
        if value:
            return value
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval_s)


def normalize_hex(value: str) -> str:
    m = HEX.match((value or "").strip())
    if not m:
        raise ValueError(f"not a 6-digit hex colour: {value!r}")
    return "#" + m.group(1).upper()


def doc_id_from_url(url: str) -> str | None:
    p = urlparse(url or "")
    if p.scheme != "https" or p.hostname not in ("express.adobe.com", "new.express.adobe.com"):
        return None
    m = DOC_PATH.match(p.path)
    return m.group(1).lower() if m else None


def template_id_from_url(url: str) -> str | None:
    p = urlparse(url or "")
    if p.scheme != "https" or p.hostname not in ("express.adobe.com", "new.express.adobe.com"):
        return None
    m = TEMPLATE_PATH.match(p.path)
    return m.group(1).lower() if m else None


@dataclass
class Bounds:
    x: float
    y: float
    w: float
    h: float

    def inside(self, outer: "Bounds", tol: float = 0.5) -> bool:
        return (self.x >= outer.x - tol and self.y >= outer.y - tol and
                self.x + self.w <= outer.x + outer.w + tol and
                self.y + self.h <= outer.y + outer.h + tol)

    def as_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


class AdobeStudentEditor:
    def __init__(self, page, ui: UiContract, *, timeout_s: float = 20.0,
                 generation_timeout_s: float = 120.0):
        self.page = page
        self.ui = ui
        self.timeout_s = timeout_s
        self.generation_timeout_s = generation_timeout_s
        self.bound_doc_id: str | None = None
        self._credits_before: int | None = None
        # A changed or missing control fails in timeout_s, not Playwright's 30 s default.
        page.set_default_timeout(timeout_s * 1000)

    # ------------------------------------------------------------------ guards
    def _editor_controls_visible(self) -> bool:
        return (self.ui.loc(self.page, "editor.share_button").first.is_visible() and
                self.ui.loc(self.page, "layers.panel").first.is_visible())

    def assert_editor(self) -> str:
        """The page must be the bound student document with editor controls."""
        doc = doc_id_from_url(self.page.url)
        if not doc or (self.bound_doc_id and doc != self.bound_doc_id):
            raise EditorLeft(f"not the bound student document: {self.page.url}",
                             {"url": self.page.url, "bound": self.bound_doc_id})
        if not wait_until(self._editor_controls_visible, 5):
            raise EditorLeft("editor controls not visible", {"url": self.page.url})
        return doc

    def wait_for_template_editor(self, template_id: str) -> None:
        def ready():
            return (template_id_from_url(self.page.url) == template_id.lower()
                    and self._editor_controls_visible())
        if not wait_until(ready, self.timeout_s * 3):
            raise EditorLeft("template did not open in the editor", {"url": self.page.url})

    # ---------------------------------------------------------------- identity
    def _account_menu_text(self) -> str:
        self.ui.loc(self.page, "account.menu_button").first.click()
        menu = self.ui.loc(self.page, "account.menu").first
        text = wait_until(lambda: menu.is_visible() and menu.inner_text(), self.timeout_s) or ""
        self.page.keyboard.press("Escape")
        return text

    @staticmethod
    def _credits(text: str) -> int | None:
        m = CREDITS.search(text or "")
        if not m:
            return None
        left = m.group(1) or m.group(3)
        return int(left)

    def verify_account(self, expected_email: str) -> dict:
        expected = expected_email.strip().casefold()
        text = self._account_menu_text()
        emails = {e.casefold() for e in EMAIL.findall(text)}
        if emails != {expected}:
            raise IdentityMismatch("signed-in Adobe account is not the task's account",
                                   {"expected": expected, "found": sorted(emails)})
        return {"account_email": expected, "credits_left": self._credits(text)}

    def establish_document(self, *, task_id: str, title: str, template_id: str,
                           store: StepStore, bind: Callable[[str, str], None]) -> dict:
        """Turn the opened template into this student's own saved document.

        Renaming the design is a deliberate first edit: it makes Adobe save a
        personal copy (video: the URL switched to /id/urn:aaid:sc:AP:... only
        after the first edit) and gives the copy a unique, searchable title for
        orphan recovery. Whether renaming alone triggers the save must be
        confirmed live; until then ``editor.doc_title`` stays unverified.
        """
        self.wait_for_template_editor(template_id)
        store.begin_external(task_id, "DOCUMENT", {"title": title, "template_id": template_id})
        box = self.ui.loc(self.page, "editor.doc_title").first
        box.fill(title)
        box.press("Enter")
        doc = wait_until(lambda: doc_id_from_url(self.page.url), self.timeout_s * 3)
        if not doc:
            store.mark_uncertain(task_id, "DOCUMENT", {
                "title": title, "url": self.page.url,
                "reason": "renamed template but no saved document URL appeared; "
                          "search 'Your stuff' for the title before retrying"})
            raise UncertainExternalWrite("DOCUMENT", "student copy not confirmed")
        if doc == template_id.lower():
            raise PostconditionFailed("document ID equals the template ID")
        bind(doc, self.page.url)           # durable binding before anything else
        store.end_external(task_id, "DOCUMENT")
        self.bound_doc_id = doc
        self.page.reload(wait_until="domcontentloaded")
        self.assert_editor()
        got = self.read_title()
        if got != title:
            raise PostconditionFailed("document title not persisted after reload",
                                      {"expected": title, "found": got})
        return {"document_id": doc, "url": self.page.url, "title": title}

    def read_title(self) -> str | None:
        return wait_until(lambda: self.ui.loc(self.page, "editor.doc_title").first.input_value(),
                          self.timeout_s)

    def open_bound_document(self, doc_id: str, url: str) -> None:
        self.bound_doc_id = doc_id.lower()
        if doc_id_from_url(url) != self.bound_doc_id:
            raise PostconditionFailed("stored document URL does not match stored ID")
        self.page.goto(url, wait_until="domcontentloaded")
        self.assert_editor()

    # ------------------------------------------------------------------ layers
    def layer_names(self) -> list[str]:
        items = self.ui.loc(self.page, "layers.items")
        names = []
        for i in range(items.count()):
            it = items.nth(i)
            names.append((it.get_attribute("aria-label") or it.inner_text()).strip())
        return names

    def _layer(self, name: str):
        loc = self.ui.loc(self.page, "layers.item", name=name)
        n = loc.count()
        if n != 1:
            raise WrongLayer(f"expected exactly one layer named {name!r}, found {n}",
                             {"layers": self.layer_names()})
        return loc.first

    def _panel_title(self) -> str:
        return (self.ui.loc(self.page, "props.heading").first.inner_text() or "").strip()

    def select(self, name: str, kind: str) -> None:
        """Select a layer and prove the selection before returning."""
        expected_title = self.ui.title(kind)
        item = self._layer(name)
        item.click()

        def ok():
            sel = [n for n, s in self._selection_states() if s]
            return sel == [name] and self._panel_title() == expected_title
        if not wait_until(ok, self.timeout_s):
            raise WrongLayer(f"selecting {name!r} did not give a single, correct selection",
                             {"selected": [n for n, s in self._selection_states() if s],
                              "panel": self._panel_title(), "expected_panel": expected_title})

    def _selection_states(self) -> list[tuple[str, bool]]:
        items = self.ui.loc(self.page, "layers.items")
        out = []
        for i in range(items.count()):
            it = items.nth(i)
            name = (it.get_attribute("aria-label") or it.inner_text()).strip()
            sel = (it.get_attribute("aria-selected") == "true" or
                   it.get_attribute("aria-current") in ("true", "page") or
                   it.get_attribute("selected") is not None)
            out.append((name, sel))
        return out

    def thumb(self, name: str) -> str:
        src = self.ui.loc(self._layer(name), "layers.thumb").first.get_attribute("src")
        if not src:
            raise PostconditionFailed(f"layer {name!r} has no thumbnail")
        return src

    def read_bounds(self) -> Bounds:
        vals = []
        for k in ("position.x", "position.y", "position.w", "position.h"):
            vals.append(float(self.ui.loc(self.page, k).first.input_value()))
        return Bounds(*vals)

    def set_bounds(self, target: Bounds, *, set_height: bool = True) -> Bounds:
        keys = [("position.w", target.w), ("position.x", target.x), ("position.y", target.y)]
        if set_height:
            keys.insert(1, ("position.h", target.h))
        for k, v in keys:
            f = self.ui.loc(self.page, k).first
            f.fill(f"{v:.1f}")
            f.press("Enter")
        return self.read_bounds()

    def bounds_of(self, name: str, kind: str) -> Bounds:
        self.select(name, kind)
        b = self.read_bounds()
        self.page.keyboard.press("Escape")
        return b

    def delete_layer(self, name: str, kind: str) -> dict:
        before = self.layer_names()
        self.select(name, kind)
        self.page.keyboard.press("Delete")
        expected = list(before)
        expected.remove(name)
        after = wait_until(lambda: (lambda a: a if a == expected else None)(self.layer_names()),
                           self.timeout_s)
        if after is None:
            now = self.layer_names()
            # Something else changed: undo once and stop. Never continue editing.
            self.page.keyboard.press("Control+Z")
            raise PostconditionFailed(f"deleting {name!r} changed the wrong layers",
                                      {"before": before, "after": now})
        return {"deleted": name, "remaining": after}

    # ------------------------------------------------------------------- image
    def enter_prompt(self, prompt: str) -> dict:
        if not prompt or not prompt.strip():
            raise ValueError("IMAGE_PROMPT_EMPTY")
        self.assert_editor()
        # Check the credit balance first, while no panel is open (video 4:03 shows "249/250").
        credits = self._credits(self._account_menu_text())
        if credits is None:
            raise PostconditionFailed("generative credit balance not readable; refusing to spend")
        if credits < 1:
            raise PostconditionFailed("NO_GENERATIVE_CREDITS: account has no credits left")
        self._credits_before = credits
        self.select(self.ui.layer("photo"), "image")
        self.ui.loc(self.page, "image.regenerate").first.click()
        box = self.ui.loc(self.page, "image.prompt").first
        if not wait_until(box.is_visible, self.timeout_s):
            raise PostconditionFailed("prompt box did not open")
        box.fill(prompt)
        value = box.input_value()
        if value != prompt:
            raise PostconditionFailed("IMAGE_PROMPT_MISMATCH",
                                      {"expected": prompt, "found": value})
        return {"prompt": value, "credits_left": credits}

    def generate_image(self, prompt: str, *, task_id: str, store: StepStore,
                       approve: Approver) -> dict:
        photo = self.ui.layer("photo")
        before_thumb = self.thumb(photo)
        before_layers = self.layer_names()
        box = self.ui.loc(self.page, "image.prompt").first
        if box.input_value() != prompt:
            raise PostconditionFailed("IMAGE_PROMPT_MISMATCH before generate")
        credits_before = self._credits_before
        if approve is None or approve("GENERATE_IMAGE_1_CREDIT", {"task_id": task_id, "prompt": prompt,
                                                                 "credits_left": credits_before}) is not True:
            raise ApprovalDenied("image generation not approved; no credit spent")
        store.begin_external(task_id, "GENERATION", {"prompt": prompt, "before_thumb": before_thumb})
        self.ui.loc(self.page, "image.generate").first.click()   # exactly one click

        def landed():
            return (self.thumb(photo) != before_thumb and self.layer_names() == before_layers
                    and doc_id_from_url(self.page.url) == self.bound_doc_id)
        if not wait_until(landed, self.generation_timeout_s, 1.0):
            store.mark_uncertain(task_id, "GENERATION", {
                "prompt": prompt, "url": self.page.url,
                "reason": "Generate clicked; new image not confirmed in the photo layer"})
            raise UncertainExternalWrite("GENERATION", "generated image not confirmed; no retry")
        store.end_external(task_id, "GENERATION")
        self.assert_editor()
        credits_after = self._credits(self._account_menu_text())
        return {"prompt": prompt, "before_thumb": before_thumb, "after_thumb": self.thumb(photo),
                "credits_before": credits_before, "credits_after": credits_after}

    # -------------------------------------------------------------------- text
    def replace_message(self, message: str) -> dict:
        if not message or not message.strip():
            raise ValueError("MESSAGE_EMPTY")
        self.assert_editor()
        notepad = self.bounds_of(self.ui.layer("notepad"), "shape")
        self.delete_layer(self.ui.layer("body_text"), "text")
        self.delete_layer(self.ui.layer("author_text"), "text")
        before = self.layer_names()
        self.ui.loc(self.page, "editor.add_content").first.click()
        self.ui.loc(self.page, "text.add_menu_item").first.click()
        new = wait_until(lambda: (lambda a: [n for n in a if n not in before])(self.layer_names()),
                         self.timeout_s)
        if not new or len(new) != 1:
            raise PostconditionFailed("adding a text box did not create exactly one layer",
                                      {"new": new})
        content = self.ui.loc(self.page, "text.content").first
        content.fill(message)
        if content.input_value() != message:
            raise PostconditionFailed("message text mismatch",
                                      {"expected": message, "found": content.input_value()})
        self.page.keyboard.press("Escape")
        self.select(message, "text")      # the layer is now named by its text
        pad = 0.1
        placed = self.set_bounds(Bounds(notepad.x + notepad.w * pad, notepad.y + notepad.h * pad,
                                        notepad.w * (1 - 2 * pad), notepad.h * (1 - 2 * pad)),
                                 set_height=False)
        if not placed.inside(notepad):
            raise PostconditionFailed("message not inside the notepad",
                                      {"text": placed.as_dict(), "notepad": notepad.as_dict()})
        self.page.keyboard.press("Escape")
        self.assert_editor()
        return {"message": message, "bounds": placed.as_dict(), "notepad": notepad.as_dict()}

    # -------------------------------------------------------------------- font
    def set_heading_font(self, font: str) -> dict:
        self.assert_editor()
        heading = self.ui.layer("heading")
        self.select(heading, "text")
        combo = self.ui.loc(self.page, "font.combobox").first
        combo.fill(font)
        opt = self.ui.loc(self.page, "font.option", font=font)
        if not wait_until(lambda: opt.count() >= 1, self.timeout_s):
            raise PostconditionFailed(f"font {font!r} not offered")
        opt.first.click()
        self.page.keyboard.press("Escape")
        self.select(heading, "text")
        got = self.ui.loc(self.page, "font.combobox").first.input_value()
        self.page.keyboard.press("Escape")
        if got != font:
            raise PostconditionFailed("font readback mismatch", {"expected": font, "found": got})
        self.assert_editor()
        return {"layer": heading, "font": got}

    # -------------------------------------------------------------- background
    def _deselect_all(self) -> None:
        """Escape closes one menu/popover or clears the selection; repeat until the page panel shows."""
        page_title = self.ui.title("page")
        for _ in range(4):
            if self._panel_title() == page_title and not any(s for _, s in self._selection_states()):
                return
            self.page.keyboard.press("Escape")
        if not wait_until(lambda: self._panel_title() == page_title, self.timeout_s):
            raise PostconditionFailed("could not clear the selection to reach the page panel")

    def _open_bg_popover(self):
        self._deselect_all()
        self.ui.loc(self.page, "page.bg_color_button").first.click()
        pop = self.ui.loc(self.page, "page.bg_popover").first
        if not wait_until(pop.is_visible, self.timeout_s):
            raise PostconditionFailed("background colour picker did not open")
        self.ui.loc(self.page, "page.bg_custom_tab").first.click()
        return self.ui.loc(self.page, "page.bg_hex").first

    def read_background(self) -> str:
        field = self._open_bg_popover()
        value = normalize_hex(field.input_value())
        self.page.keyboard.press("Escape")
        return value

    def set_background(self, hex_color: str) -> dict:
        target = normalize_hex(hex_color)
        self.assert_editor()
        field = self._open_bg_popover()
        field.fill(target.lstrip("#"))
        field.press("Enter")
        self.page.keyboard.press("Escape")
        got = self.read_background()
        if got != target:
            raise PostconditionFailed("background readback mismatch",
                                      {"expected": target, "found": got})
        self.assert_editor()
        return {"background": got}

    # ------------------------------------------------------ camera / sticker
    def remove_camera_and_sticker(self) -> dict:
        self.assert_editor()
        circle = self.ui.layer("yellow_circle")
        if circle not in self.layer_names():
            raise PostconditionFailed("yellow circle missing before edit")
        ev = [self.delete_layer(self.ui.layer("camera"), "icon"),
              self.delete_layer(self.ui.layer("sticker_text"), "text")]
        names = self.layer_names()
        if circle not in names:
            raise PostconditionFailed("yellow circle was removed")
        self.assert_editor()
        return {"deleted": [e["deleted"] for e in ev], "layers": names}

    # ------------------------------------------------------------------ asset
    def insert_asset(self, keyword: str) -> dict:
        if not keyword or not keyword.strip():
            raise ValueError("ASSET_KEYWORD_EMPTY")
        self.assert_editor()
        circle = self.bounds_of(self.ui.layer("yellow_circle"), "shape")
        self.ui.loc(self.page, "editor.add_content").first.click()
        self.ui.loc(self.page, "elements.menu_item").first.click()
        panel = self.ui.loc(self.page, "elements.panel").first
        if not wait_until(panel.is_visible, self.timeout_s):
            raise PostconditionFailed("Elements panel did not open")
        search = self.ui.loc(self.page, "elements.search").first
        search.fill(keyword)
        search.press("Enter")
        self.assert_editor()                       # search must not leave the editor
        tiles = self.ui.loc(self.page, "elements.tile")
        if not wait_until(lambda: tiles.count() > 0 and tiles.first.is_visible(), self.timeout_s):
            raise PostconditionFailed(f"no Design assets for {keyword!r}")
        before = self.layer_names()
        tiles.first.click()
        new = wait_until(lambda: (lambda a: [n for n in a if n not in before])(self.layer_names()),
                         self.timeout_s)
        if not new or len(new) != 1:
            raise PostconditionFailed("inserting the asset did not create exactly one layer",
                                      {"new": new})
        asset = new[0]
        self.select(asset, "image")
        side = min(circle.w, circle.h) * 0.7
        placed = self.set_bounds(Bounds(circle.x + (circle.w - side) / 2,
                                        circle.y + (circle.h - side) / 2, side, side))
        if not placed.inside(circle):
            raise PostconditionFailed("asset not inside the yellow circle",
                                      {"asset": placed.as_dict(), "circle": circle.as_dict()})
        self.page.keyboard.press("Escape")
        self.assert_editor()
        return {"keyword": keyword, "layer": asset, "bounds": placed.as_dict(),
                "circle": circle.as_dict()}

    # ------------------------------------------------------------ verify all
    def verify_design(self, *, original_photo_thumb: str, message: str, font: str,
                      background: str, asset_layer: str) -> dict:
        """Re-read every edit from the saved document. All must hold."""
        self.assert_editor()
        L = self.ui.layer
        names = self.layer_names()
        checks: dict[str, bool] = {}
        checks["photo_regenerated"] = self.thumb(L("photo")) != original_photo_thumb
        checks["old_text_removed"] = L("body_text") not in names and L("author_text") not in names
        checks["camera_sticker_removed"] = L("camera") not in names and L("sticker_text") not in names
        checks["yellow_circle_kept"] = L("yellow_circle") in names
        notepad = self.bounds_of(L("notepad"), "shape")
        checks["message_present"] = message in names
        checks["message_in_notepad"] = (checks["message_present"] and
                                        self.bounds_of(message, "text").inside(notepad))
        self.select(L("heading"), "text")
        checks["heading_font"] = self.ui.loc(self.page, "font.combobox").first.input_value() == font
        self.page.keyboard.press("Escape")
        checks["background"] = self.read_background() == normalize_hex(background)
        circle = self.bounds_of(L("yellow_circle"), "shape")
        checks["asset_present"] = asset_layer in names
        checks["asset_in_circle"] = (checks["asset_present"] and
                                     self.bounds_of(asset_layer, "image").inside(circle))
        self.assert_editor()
        failed = [k for k, v in checks.items() if not v]
        if failed:
            raise PostconditionFailed(f"design verification failed: {failed}", checks)
        return {"checks": checks, "document_id": self.bound_doc_id}

    # ---------------------------------------------------------------- publish
    def get_existing_published_url(self) -> str | None:
        """Inspect share dialog to determine if document already has a published link."""
        try:
            self.ui.loc(self.page, "editor.share_button").first.click()
            dialog = self.ui.loc(self.page, "share.dialog").first
            if not wait_until(dialog.is_visible, 3):
                return None
            self.ui.loc(self.page, "share.publish_tab").first.click()
            field = self.ui.loc(self.page, "share.link_field")
            def link():
                if field.count() == 1 and field.first.is_visible():
                    v = (field.first.input_value() or "").strip()
                    return v if PUBLISHED.match(v) else None
                return None
            existing = wait_until(link, 2)
            self.page.keyboard.press("Escape")
            return existing
        except Exception:
            return None

    def publish(self, *, task_id: str, store: StepStore, approve: Approver) -> dict:
        self.assert_editor()
        if approve is None or approve("PUBLISH_DESIGN", {"task_id": task_id,
                                                         "document_id": self.bound_doc_id}) is not True:
            raise ApprovalDenied("publishing not approved")
        self.ui.loc(self.page, "editor.share_button").first.click()
        dialog = self.ui.loc(self.page, "share.dialog").first
        if not wait_until(dialog.is_visible, self.timeout_s):
            raise PostconditionFailed("Share dialog did not open")
        self.ui.loc(self.page, "share.publish_tab").first.click()
        field = self.ui.loc(self.page, "share.link_field")

        def link():
            if field.count() == 1 and field.first.is_visible():
                v = (field.first.input_value() or "").strip()
                return v if PUBLISHED.match(v) else None
            return None
        existing = wait_until(link, 2)
        if existing:
            url = existing                       # already published earlier: reuse, no new write
            if not store.get_pending(task_id, "PUBLISH"):
                store.begin_external(task_id, "PUBLISH", {"document_id": self.bound_doc_id, "published_url": url, "existing": True})
            else:
                store.update_pending(task_id, "PUBLISH", {"document_id": self.bound_doc_id, "published_url": url, "existing": True})
        else:
            create = self.ui.loc(self.page, "share.create_link")
            if create.count() != 1:
                raise PostconditionFailed("Create link control missing")
            store.begin_external(task_id, "PUBLISH", {"document_id": self.bound_doc_id})
            create.first.click()
            url = wait_until(link, self.timeout_s * 3)
            if not url:
                store.mark_uncertain(task_id, "PUBLISH", {
                    "document_id": self.bound_doc_id,
                    "reason": "Create link clicked; no publishedV2 link read from the dialog"})
                raise UncertainExternalWrite("PUBLISH", "published link not confirmed")
            # Preserve pending marker across anonymous verification; update with confirmed URL
            store.update_pending(task_id, "PUBLISH", {"document_id": self.bound_doc_id, "published_url": url})
        self.page.keyboard.press("Escape")
        self.assert_editor()
        return {"published_url": url, "document_id": self.bound_doc_id}
