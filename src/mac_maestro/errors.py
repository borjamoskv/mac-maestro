from .models import ElementMatch, VerificationStatus


class MacMaestroError(Exception):
    """Base exception for mac_maestro."""

    code = "mac_maestro_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        verification_status: VerificationStatus = "not_applicable",
        may_have_modified: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code or type(self).code
        self.verification_status = verification_status
        self.may_have_modified = may_have_modified


class ElementNotFoundError(MacMaestroError):
    """Raised when no matching accessibility element is found."""

    code = "element_not_found"


class ElementAmbiguousError(MacMaestroError):
    """Raised when more than one candidate matches with similar confidence."""

    code = "element_ambiguous"


class ActionExecutionError(MacMaestroError):
    """Raised when an action cannot be executed on a matched element."""

    code = "action_failed"


class SafetyViolationError(MacMaestroError):
    """Raised when an action is blocked by safety policy."""

    code = "safety_rejected"


class ConfidenceBelowThresholdError(MacMaestroError):
    """Raised when the best element match is below the configured min_confidence threshold.

    Attributes:
        score: The best match score found.
        threshold: The required minimum threshold.
        candidates: All candidate matches found, in descending score order.
    """

    code = "confidence_below_threshold"

    def __init__(
        self,
        score: float,
        threshold: float,
        candidates: list[ElementMatch],
    ) -> None:
        self.score = score
        self.threshold = threshold
        self.candidates = candidates
        super().__init__(
            f"Best match score {score:.2f} is below min_confidence={threshold:.2f}. "
            f"{len(candidates)} candidate(s) found."
        )
