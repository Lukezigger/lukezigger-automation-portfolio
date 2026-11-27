"""Typed failures for the R11 student workflow.

Every failure stops the task. None of them is ever converted into success.
"""


class WorkflowError(RuntimeError):
    """A step could not prove its postcondition. Safe to retry after review."""

    code = "WORKFLOW_ERROR"

    def __init__(self, message: str, evidence: dict | None = None):
        super().__init__(f"{self.code}: {message}")
        self.evidence = evidence or {}


class UiContractUnverified(WorkflowError):
    """A selector needed for a live action has not been confirmed on a test account."""

    code = "UI_CONTRACT_UNVERIFIED"


class EditorLeft(WorkflowError):
    """The page is no longer the bound student document in the editor."""

    code = "EDITOR_LEFT"


class WrongLayer(WorkflowError):
    """The selected object is not the expected layer; nothing destructive was done."""

    code = "WRONG_LAYER"


class PostconditionFailed(WorkflowError):
    code = "POSTCONDITION_FAILED"


class ApprovalDenied(WorkflowError):
    code = "APPROVAL_DENIED"


class IdentityMismatch(WorkflowError):
    code = "IDENTITY_MISMATCH"


class UncertainExternalWrite(WorkflowError):
    """An external write may or may not have happened. Never retried automatically."""

    code = "UNCERTAIN_EXTERNAL_WRITE"

    def __init__(self, kind: str, message: str, evidence: dict | None = None):
        self.kind = kind  # GENERATION | PUBLISH | FORM | MONDAY
        super().__init__(f"{kind}: {message}", evidence)
