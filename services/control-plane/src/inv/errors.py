from dataclasses import dataclass


@dataclass
class DomainError(Exception):
    code: str
    detail: str
    status: int = 409
    retryable: bool = False
    #: Stored Evidence that explains this refusal, when there is one.
    evidence_id: str | None = None

    def __str__(self) -> str:
        return f"{self.code}: {self.detail}"


class CheckpointUnsupported(DomainError):
    """The Node explicitly denied checkpoint support for this exact image."""
