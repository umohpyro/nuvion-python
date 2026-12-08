from __future__ import annotations

from typing import Any, Dict, List, Optional

#: One field Nuvion objected to, as it sent it: ``{"to_currency": {"type": ..., "message": ...}}``.
Validation = Dict[str, Dict[str, Any]]


class NuvionError(Exception):
    """Every error this package raises."""


class NuvionApiError(NuvionError):
    """Nuvion answered with an error."""

    def __init__(
        self,
        status: int,
        type: Optional[str],
        message: str,
        validations: Optional[List[Validation]] = None,
        request_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        #: The HTTP status.
        self.status = status
        #: Nuvion's error type, such as ``error_transfer_insufficient_funds``.
        self.type = type
        self.message = message
        #: The fields Nuvion objected to.
        self.validations: List[Validation] = validations or []
        #: The ``x-request-id`` header, to quote to Nuvion support.
        self.request_id = request_id

    @property
    def is_duplicate(self) -> bool:
        """409: the reference was already used. For a transfer, look it up by ``unique_reference`` rather than sending again."""
        return self.status == 409

    @property
    def is_outcome_unknown(self) -> bool:
        """408, 429 or 5xx: Nuvion may or may not have acted. Check before repeating a request that moves money."""
        return self.status in (408, 429) or self.status >= 500


class NuvionConnectionError(NuvionError):
    """
    No answer came back: a network failure or a timeout. For a write, Nuvion may or may not have acted, so look the
    record up (a transfer by its ``unique_reference``) before sending it again.
    """


class SignatureVerificationError(NuvionError):
    """A webhook failed verification: missing headers, a wrong signature, or a timestamp outside the window."""


class TransferOutcomeUnknownError(NuvionError):
    """
    ``transfers.send`` could not learn whether the transfer was made: every attempt ended without an answer and the
    lookup by ``unique_reference`` found nothing. Send again later with the same ``unique_reference`` (Nuvion refuses
    a second transfer with it), never with a new one.
    """

    def __init__(self, unique_reference: str) -> None:
        super().__init__(
            f"Could not confirm the transfer {unique_reference}. "
            "Send it again later with the same unique_reference, never a new one."
        )
        self.unique_reference = unique_reference


class TransferReferenceConflictError(NuvionError):
    """
    The ``unique_reference`` given to ``transfers.send`` already belongs to a transfer with a different account,
    amount, currency or payment type. That is a bug in the caller: one reference per payment. The existing transfer
    is on ``transfer``.
    """

    def __init__(self, transfer: Dict[str, Any]) -> None:
        super().__init__(f"The unique_reference {transfer.get('unique_reference')} is already used by a different transfer.")
        self.transfer = transfer
