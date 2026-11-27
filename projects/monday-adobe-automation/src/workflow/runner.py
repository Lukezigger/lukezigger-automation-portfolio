"""Runs one authorized student task through the ordered, evidence-backed steps.

Resume rules: a recorded step is skipped; an unfinished or uncertain external
write stops the task for manual reconciliation; every run starts in a fresh
isolated browser context that is always closed.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable

from .adobe_editor import AdobeStudentEditor, Approver, template_id_from_url
from .errors import IdentityMismatch, PostconditionFailed, UncertainExternalWrite, WorkflowError
from .external import GoogleFormSubmitter, MondayStatusWriter, verify_published_anonymously
from .state import StepStore
from .ui_contract import UiContract

log = logging.getLogger(__name__)


@dataclass
class WorkflowConfig:
    template_url: str
    form_url: str
    board_group: str = "SET 247"         # monday.com group
    form_group: str = "Group 7"          # SPOC group on the Google Form
    participant_name: str = "Operator Name"
    font: str = "Fredoka"
    background: str = "#AE72F9"
    done_status: str = "Done"
    title_prefix: str = "LZ-SET247"
    require_monday_link: bool = False
    monday_link_column: str = "Activity Link"
    daily_limit: int = 300


@dataclass
class StudentTask:
    pulse_id: str
    group: str
    email: str
    password: str = field(repr=False)       # never printed or logged
    prompt: str          # Excel Column A
    message: str         # Excel Column B
    keyword: str         # Excel Column C
    prompt_id: int | None = None

    @property
    def task_id(self) -> str:
        return str(self.pulse_id)


def _norm(s: str) -> str:
    return " ".join((s or "").casefold().split())


class StudentTaskRunner:
    def __init__(self, *, db, store: StepStore, ui: UiContract, cfg: WorkflowConfig,
                 new_isolated_context: Callable[[], tuple], login: Callable,
                 anon_browser, new_form_page: Callable[[], tuple], monday_page,
                 approve: Approver):
        self.db, self.store, self.ui, self.cfg = db, store, ui, cfg
        self.new_isolated_context = new_isolated_context
        self.login = login
        self.anon_browser = anon_browser
        self.new_form_page = new_form_page
        self.monday_page = monday_page
        self.approve = approve

    def title_for(self, task: StudentTask) -> str:
        return f"{self.cfg.title_prefix}-{task.pulse_id}"

    # ------------------------------------------------------------------ run
    def run(self, task: StudentTask) -> dict:
        tid = task.task_id
        self.ui.require_all()                 # before any login or page action
        self.store.assert_no_uncertainty(tid)
        if self.store.done(tid, "DONE"):
            return {"task_id": tid, "status": "DONE", "skipped": True}
        self._identify(task)
        if not self.store.done(tid, "PUBLISHED_VERIFIED"):
            self._adobe_phase(task)
        self._form_phase(task)
        self._monday_phase(task)
        self.store.record(tid, "DONE", {"steps": self.store.completed(tid)})
        self._sync_db_done(task)
        return {"task_id": tid, "status": "DONE"}

    def _sync_db_done(self, task: StudentTask) -> None:
        """Synchronize completed task and prompt usage back to SQLite tasks/prompts tables."""
        tid = task.task_id
        pub_ev = self.store.evidence(tid, "PUBLISHED_VERIFIED") or {}
        pub_link = pub_ev.get("published_url")
        if task.prompt_id is not None and hasattr(self.db, "mark_prompt_used"):
            try:
                self.db.mark_prompt_used(int(task.prompt_id))
            except Exception:
                log.exception("marking prompt %s used failed", task.prompt_id)
        if hasattr(self.db, "update_task_status"):
            try:
                self.db.update_task_status(
                    tid,
                    "DONE",
                    prompt_id=task.prompt_id,
                    generated_link=pub_link,
                    form_submitted=True,
                    monday_updated=True,
                )
            except Exception:
                log.exception("updating SQLite DONE status for task %s failed", tid)

    # ------------------------------------------------------------- identify
    def _identify(self, task: StudentTask) -> None:
        tid = task.task_id
        if not str(task.pulse_id).isdecimal():
            raise IdentityMismatch("monday task has no stable numeric pulse ID")
        if _norm(task.group) != _norm(self.cfg.board_group):
            raise IdentityMismatch("task is not in the assigned monday group",
                                   {"group": task.group, "assigned": self.cfg.board_group})
        if not task.email or "@" not in task.email or not task.password:
            raise IdentityMismatch("row has no Adobe email/password pair")
        for name, value in (("Column A", task.prompt), ("Column B", task.message),
                            ("Column C", task.keyword)):
            if not value or not value.strip():
                raise PostconditionFailed(f"Excel {name} is empty")
        if not self.store.done(tid, "TASK_IDENTIFIED"):
            self.store.record(tid, "TASK_IDENTIFIED", {"pulse_id": tid, "group": task.group,
                                                       "email": task.email.lower()})
        prev = self.store.evidence(tid, "TASK_IDENTIFIED")
        if prev["email"] != task.email.lower():
            raise IdentityMismatch("row email changed since the task was identified",
                                   {"before": prev["email"]})

    # ---------------------------------------------------------------- adobe
    def _adobe_phase(self, task: StudentTask) -> None:
        tid = task.task_id
        ctx, page = self.new_isolated_context()
        try:
            if ctx.cookies():
                raise IdentityMismatch("Adobe context is not fresh (cookies present)")
            self.login(page, task.email, task.password, self.cfg.template_url)
            ed = AdobeStudentEditor(page, self.ui)     # after sign-in: its short timeouts are for editing
            acct = ed.verify_account(task.email)       # every run, not only the first
            if not self.store.done(tid, "ADOBE_AUTHENTICATED"):
                self.store.record(tid, "ADOBE_AUTHENTICATED", acct)

            bound = self.db.get_student_document(tid)
            if not self.store.done(tid, "DOCUMENT_BOUND") and bound:
                # A previous run bound the copy but stopped before recording the step:
                # reopen that copy, never create a second one.
                if bound["adobe_email"] != task.email.strip().lower():
                    raise IdentityMismatch("document is bound to another account")
                ed.open_bound_document(bound["document_id"], bound["document_url"])
                title = ed.read_title()
                if title != self.title_for(task):
                    raise PostconditionFailed("bound document title differs",
                                              {"expected": self.title_for(task), "found": title})
                self.store.record(tid, "DOCUMENT_BOUND", {
                    "document_id": bound["document_id"], "url": bound["document_url"], "title": title,
                    # No later step can have run, so the photo is still the template's.
                    "original_photo_thumb": ed.thumb(self.ui.layer("photo")), "recovered": True})
            if not self.store.done(tid, "DOCUMENT_BOUND"):
                template_id = template_id_from_url(self.cfg.template_url)
                if not template_id:
                    raise PostconditionFailed("configured template URL is not a template")
                doc = ed.establish_document(
                    task_id=tid, title=self.title_for(task), template_id=template_id,
                    store=self.store,
                    bind=lambda d, u: self.db.bind_student_document(tid, task.email, d, u))
                doc["original_photo_thumb"] = ed.thumb(self.ui.layer("photo"))
                self.store.record(tid, "DOCUMENT_BOUND", doc)
            elif not ed.bound_doc_id:
                bound = self.db.get_student_document(tid)
                ev = self.store.evidence(tid, "DOCUMENT_BOUND")
                if not bound or bound["document_id"] != ev["document_id"]:
                    raise IdentityMismatch("stored document binding disagrees with step ledger")
                if bound["adobe_email"] != task.email.strip().lower():
                    raise IdentityMismatch("document is bound to another account")
                ed.open_bound_document(bound["document_id"], bound["document_url"])

            if not self.store.done(tid, "IMAGE_APPLIED"):
                ed.enter_prompt(task.prompt)
                self.store.record(tid, "IMAGE_APPLIED", ed.generate_image(
                    task.prompt, task_id=tid, store=self.store, approve=self.approve))
            if not self.store.done(tid, "TEXT_VERIFIED"):
                self.store.record(tid, "TEXT_VERIFIED", ed.replace_message(task.message))
            if not self.store.done(tid, "FONT_VERIFIED"):
                self.store.record(tid, "FONT_VERIFIED", ed.set_heading_font(self.cfg.font))
            if not self.store.done(tid, "BACKGROUND_VERIFIED"):
                self.store.record(tid, "BACKGROUND_VERIFIED", ed.set_background(self.cfg.background))
            if not self.store.done(tid, "LAYERS_VERIFIED"):
                self.store.record(tid, "LAYERS_VERIFIED", ed.remove_camera_and_sticker())
            if not self.store.done(tid, "ASSET_VERIFIED"):
                self.store.record(tid, "ASSET_VERIFIED", ed.insert_asset(task.keyword))

            # Always re-verify the whole saved design before publishing, even on resume.
            design = ed.verify_design(
                original_photo_thumb=self.store.evidence(tid, "DOCUMENT_BOUND")["original_photo_thumb"],
                message=task.message, font=self.cfg.font, background=self.cfg.background,
                asset_layer=self.store.evidence(tid, "ASSET_VERIFIED")["layer"])
            if not self.store.done(tid, "DESIGN_VERIFIED"):
                self.store.record(tid, "DESIGN_VERIFIED", design)

            pub = ed.publish(task_id=tid, store=self.store, approve=self.approve)
            anon = verify_published_anonymously(self.anon_browser, pub["published_url"],
                                                self.title_for(task), self.ui)
            pub.update(anon)
            self.store.end_external(tid, "PUBLISH")
            self.store.record(tid, "PUBLISHED_VERIFIED", pub)
        finally:
            try:
                ctx.close()
            except Exception:   # closing must never hide the real error
                log.exception("closing isolated Adobe context failed")

    # ----------------------------------------------------------------- form
    def _form_phase(self, task: StudentTask) -> None:
        tid = task.task_id
        if self.store.done(tid, "FORM_CONFIRMED"):
            return
        link = self.store.evidence(tid, "PUBLISHED_VERIFIED")["published_url"]
        ctx, page = self.new_form_page()          # fresh context: no restored answers
        try:
            ev = GoogleFormSubmitter(page, self.ui, self.cfg.form_url).submit(
                task_id=tid, email=task.email, link=link, group=self.cfg.form_group,
                name=self.cfg.participant_name, store=self.store, approve=self.approve)
            self.store.record(tid, "FORM_CONFIRMED", ev)
        finally:
            ctx.close()

    # --------------------------------------------------------------- monday
    def _monday_phase(self, task: StudentTask) -> None:
        tid = task.task_id
        if self.store.done(tid, "MONDAY_CONFIRMED"):
            return
        link = self.store.evidence(tid, "PUBLISHED_VERIFIED")["published_url"]
        writer = MondayStatusWriter(
            self.monday_page,
            self.ui,
            require_link=self.cfg.require_monday_link,
            link_column=self.cfg.monday_link_column,
        )
        ev = writer.set_status_and_link(
            task_id=tid,
            pulse_id=task.pulse_id,
            status=self.cfg.done_status,
            link=link,
            store=self.store,
            approve=self.approve,
        )
        self.store.record(tid, "MONDAY_CONFIRMED", ev)


def _sync_db_stopped(db, task: StudentTask, err: Exception) -> None:
    """Persist stopped/quarantined task outcome in SQLite without hiding original error."""
    if not hasattr(db, "update_task_status"):
        return
    if isinstance(err, UncertainExternalWrite):
        status = f"FAILED_UNCERTAIN_{err.kind}" if getattr(err, "kind", None) else "FAILED_UNCERTAIN"
        inc_retry = False
    else:
        status = "FAILED"
        inc_retry = True
    try:
        db.update_task_status(
            task.task_id,
            status,
            prompt_id=task.prompt_id,
            error_message=str(err),
            increment_retry=inc_retry,
        )
    except Exception:
        log.exception("recording stopped status for task %s failed", task.task_id)


def run_tasks(runner: StudentTaskRunner, tasks: list[StudentTask], *, max_daily: int | None = None) -> list[dict]:
    """Run tasks one after another up to the configured daily limit (max 300); failures never halt subsequent eligible rows."""
    raw_limit = max_daily if max_daily is not None else getattr(runner.cfg, "daily_limit", 300)
    daily_limit = min(max(0, int(raw_limit)), 300)
    completed_today = 0
    if hasattr(runner.db, "get_daily_metrics"):
        try:
            completed_today = int(runner.db.get_daily_metrics().get("completed_count", 0))
        except Exception:
            completed_today = 0

    results = []
    for t in tasks:
        if completed_today >= daily_limit:
            log.info("Daily completion limit reached (%s/%s); stopping batch.", completed_today, daily_limit)
            break
        try:
            res = runner.run(t)
            results.append(res)
            if res.get("status") == "DONE" and not res.get("skipped"):
                completed_today += 1
        except WorkflowError as e:
            log.error("task %s stopped: %s", t.task_id, e)
            _sync_db_stopped(runner.db, t, e)
            results.append({"task_id": t.task_id, "status": "STOPPED", "error": str(e),
                            "evidence": e.evidence})
        except Exception as e:  # e.g. a Playwright timeout on a changed UI: still a stop, never success
            log.exception("task %s stopped on unexpected error", t.task_id)
            _sync_db_stopped(runner.db, t, e)
            results.append({"task_id": t.task_id, "status": "STOPPED",
                            "error": f"UNEXPECTED: {type(e).__name__}: {e}", "evidence": {}})
    return results
