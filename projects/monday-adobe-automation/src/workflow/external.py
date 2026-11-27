"""Published-link check, Google Form submission and monday.com status update.

Each one reads back what it wrote and treats an unconfirmed write as UNCERTAIN.
"""
from __future__ import annotations

from urllib.parse import urlparse

from .adobe_editor import PUBLISHED, Approver, wait_until
from .errors import ApprovalDenied, PostconditionFailed, UncertainExternalWrite
from .state import StepStore
from .ui_contract import UiContract


def _norm(s: str) -> str:
    return " ".join((s or "").casefold().split())


# ---------------------------------------------------------------- published
def verify_published_anonymously(browser, url: str, title: str, ui: UiContract,
                                 timeout_s: float = 30) -> dict:
    """Open the link in a brand-new context with no cookies: proves it is public."""
    if not PUBLISHED.match(url or ""):
        raise PostconditionFailed("not a publishedV2 link", {"url": url})
    ctx = browser.new_context()
    try:
        if ctx.cookies():
            raise PostconditionFailed("anonymous context unexpectedly has cookies")
        page = ctx.new_page()
        resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
        if resp is None or resp.status >= 400:
            raise PostconditionFailed("published link did not load",
                                      {"status": None if resp is None else resp.status})
        if not PUBLISHED.match(page.url):
            raise PostconditionFailed("published link redirected away", {"final_url": page.url})
        marker = ui.loc(page, "published.title", title=title)
        if not wait_until(lambda: marker.count() >= 1 and marker.first.is_visible(), timeout_s):
            raise PostconditionFailed("published page does not show this document's title",
                                      {"title": title, "final_url": page.url})
        return {"published_url": url, "final_url": page.url, "title_seen": title}
    finally:
        ctx.close()


# --------------------------------------------------------------- google form
class GoogleFormSubmitter:
    def __init__(self, page, ui: UiContract, form_url: str, timeout_s: float = 20):
        self.page, self.ui, self.form_url, self.timeout_s = page, ui, form_url, timeout_s
        page.set_default_timeout(timeout_s * 1000)

    def _pick_radio(self, group_key: str, label: str, **params) -> str:
        group = self.ui.loc(self.page, group_key, **params).first
        radios = group.get_by_role("radio")
        target = _norm(label)
        matches = [i for i in range(radios.count())
                   if _norm(radios.nth(i).get_attribute("aria-label") or radios.nth(i).inner_text()) == target]
        if len(matches) != 1:
            raise PostconditionFailed(f"expected exactly one option {label!r}",
                                      {"matches": len(matches)})
        r = radios.nth(matches[0])
        r.click()
        if not wait_until(lambda: r.get_attribute("aria-checked") == "true", self.timeout_s):
            raise PostconditionFailed(f"option {label!r} not selected")
        checked = [i for i in range(radios.count())
                   if radios.nth(i).get_attribute("aria-checked") == "true"]
        if checked != matches:
            raise PostconditionFailed("more than one option selected")
        return r.get_attribute("aria-label") or r.inner_text()

    def submit(self, *, task_id: str, email: str, link: str, group: str, name: str,
               store: StepStore, approve: Approver) -> dict:
        if not PUBLISHED.match(link or ""):
            raise PostconditionFailed("refusing to submit a non-published link", {"link": link})
        store.assert_no_uncertainty(task_id)
        self.page.goto(self.form_url, wait_until="domcontentloaded")
        for key, value in (("form.email", email), ("form.link", link)):
            f = self.ui.loc(self.page, key).first
            f.fill(value)                       # overwrites any restored/stale value
            if f.input_value() != value:
                raise PostconditionFailed(f"{key} readback mismatch",
                                          {"expected": value, "found": f.input_value()})
        group_label = self._pick_radio("form.group_radiogroup", group)
        self.ui.loc(self.page, "form.next").first.click()
        name_label = self._pick_radio("form.name_radiogroup", name)
        details = {"task_id": task_id, "email": email, "link": link,
                   "group": group_label, "name": name_label}
        if approve is None or approve("SUBMIT_GOOGLE_FORM", details) is not True:
            raise ApprovalDenied("form submission not approved")
        store.begin_external(task_id, "FORM", details)
        self.ui.loc(self.page, "form.submit").first.click()
        conf = self.ui.loc(self.page, "form.confirmation")

        def confirmed():
            return (urlparse(self.page.url).path.endswith("/formResponse")
                    and conf.count() >= 1 and conf.first.is_visible())
        if not wait_until(confirmed, self.timeout_s):
            store.mark_uncertain(task_id, "FORM", {**details, "url": self.page.url,
                                                   "reason": "Submit clicked; no confirmation"})
            raise UncertainExternalWrite("FORM", "form confirmation not seen; never resubmitted")
        store.end_external(task_id, "FORM")
        return {**details, "confirmation_url": self.page.url}


# ------------------------------------------------------------------ monday
class MondayStatusWriter:
    """Sets one row's URL Status to Done and optionally writes the published link (Finding F-03)."""

    def __init__(self, page, ui: UiContract, timeout_s: float = 20,
                 require_link: bool = False, link_column: str = "Activity Link"):
        self.page, self.ui, self.timeout_s = page, ui, timeout_s
        self.require_link = require_link
        self.link_column = link_column
        page.set_default_timeout(timeout_s * 1000)

    def _row(self, pulse_id: str):
        if not str(pulse_id).isdecimal():
            raise PostconditionFailed("unstable monday task ID", {"pulse_id": pulse_id})
        rows = self.ui.loc(self.page, "monday.row", pulse_id=pulse_id)
        if rows.count() != 1:
            raise PostconditionFailed("expected exactly one monday row",
                                      {"pulse_id": pulse_id, "rows": rows.count()})
        return rows.first

    def _status_cell(self, pulse_id: str):
        self._row(pulse_id)
        return self.ui.loc(self.page, "monday.status_cell", pulse_id=pulse_id).first

    def _link_cell(self, pulse_id: str):
        self._row(pulse_id)
        cell = self.ui.loc(self.page, "monday.link_cell", pulse_id=pulse_id, column_name=self.link_column)
        if cell.count() != 1:
            raise PostconditionFailed(
                f"monday.com link column {self.link_column!r} missing or unresolved on row {pulse_id}",
                {"pulse_id": pulse_id, "column": self.link_column, "matches": cell.count()}
            )
        return cell.first

    def write_link(self, *, pulse_id: str, link: str) -> str:
        """Write published link into the link cell and verify exact readback."""
        cell = self._link_cell(pulse_id)
        current = cell.inner_text().strip()
        if current == link:
            return current
        cell.click()

        # Look for editable input inside the link cell
        inp = self.ui.loc(self.page, "monday.link_input", pulse_id=pulse_id, column_name=self.link_column)
        if inp.count() == 1 and inp.first.is_visible():
            target_input = inp.first
        else:
            cell_inp = cell.locator("input, textarea")
            if cell_inp.count() >= 1 and cell_inp.first.is_visible():
                target_input = cell_inp.first
            else:
                target_input = None

        if target_input:
            target_input.fill(link)
            target_input.press("Enter")
        else:
            self.page.keyboard.type(link)
            self.page.keyboard.press("Enter")

        # Read back stored value
        def readback():
            val = cell.inner_text().strip()
            if not val and cell.locator("input").count() >= 1:
                val = cell.locator("input").first.input_value().strip()
            return val if val == link else None

        stored = wait_until(readback, self.timeout_s)
        if not stored:
            got = cell.inner_text().strip()
            raise PostconditionFailed(
                f"monday.com link write readback mismatch for row {pulse_id}",
                {"expected": link, "found": got, "pulse_id": pulse_id}
            )
        return stored

    def set_status(self, *, task_id: str, pulse_id: str, status: str, link: str,
                   store: StepStore, approve: Approver) -> dict:
        return self.set_status_and_link(task_id=task_id, pulse_id=pulse_id, status=status, link=link,
                                        store=store, approve=approve)

    def set_status_and_link(self, *, task_id: str, pulse_id: str, status: str, link: str,
                            store: StepStore, approve: Approver) -> dict:
        store.assert_no_uncertainty(task_id)
        self.page.reload(wait_until="domcontentloaded")    # never decide from a stale board

        cell = self._status_cell(pulse_id)
        before_status = cell.inner_text().strip()
        status_already_done = (_norm(before_status) == _norm(status))

        # Check link if required
        link_already_done = True
        if self.require_link:
            link_cell = self._link_cell(pulse_id)
            link_already_done = (link_cell.inner_text().strip() == link)

        if status_already_done and link_already_done:
            return {"pulse_id": pulse_id, "status": before_status, "link": link, "write": "none (already set)"}

        action_name = "UPDATE_MONDAY_STATUS_AND_LINK" if self.require_link else "UPDATE_MONDAY_STATUS"
        details = {"task_id": task_id, "pulse_id": pulse_id, "from": before_status, "to": status,
                   "link": link, "require_link": self.require_link}

        if approve is None or approve(action_name, details) is not True:
            raise ApprovalDenied(f"monday.com update ({action_name}) not approved")

        store.begin_external(task_id, "MONDAY", details)

        # 1. Write link first if required
        readback_link = None
        if self.require_link and not link_already_done:
            try:
                readback_link = self.write_link(pulse_id=pulse_id, link=link)
            except Exception as e:
                store.mark_uncertain(task_id, "MONDAY", {**details, "error": str(e), "stage": "link_write"})
                raise UncertainExternalWrite("MONDAY", f"link write failed on row {pulse_id}: {e}")

        # 2. Update status to Done
        if not status_already_done:
            cell.click()
            opt = self.ui.loc(self.page, "monday.status_option", status=status)
            if not wait_until(lambda: opt.count() == 1 and opt.first.is_visible(), self.timeout_s):
                self.page.keyboard.press("Escape")
                store.mark_uncertain(task_id, "MONDAY", {**details, "error": f"option {status!r} not offered"})
                raise PostconditionFailed(f"status option {status!r} not offered")
            opt.first.click()
            cell = self._status_cell(pulse_id)
            if not wait_until(lambda: _norm(cell.inner_text()) == _norm(status), self.timeout_s):
                store.mark_uncertain(task_id, "MONDAY", {**details, "found": cell.inner_text(), "stage": "status_write"})
                raise UncertainExternalWrite("MONDAY", "status readback did not match")

        store.end_external(task_id, "MONDAY")
        final_status = self._status_cell(pulse_id).inner_text().strip()
        return {**details, "readback_status": final_status, "readback_link": readback_link or (link if self.require_link else None)}
