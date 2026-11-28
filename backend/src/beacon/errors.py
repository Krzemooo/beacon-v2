"""Domain errors: what a service says when it refuses.

Services (projects, and later the board) raise these instead of
``HTTPException``, so the same rule can be called from an HTTP route, the
worker, or a chat action without knowing about HTTP. One exception handler
in ``main.py`` turns them into responses; ``status_code`` says which.
"""


class DomainError(Exception):
    status_code = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Invalid(DomainError):
    status_code = 400


class Forbidden(DomainError):
    status_code = 403


class NotFound(DomainError):
    status_code = 404


class Conflict(DomainError):
    status_code = 409


class Unprocessable(DomainError):
    """Well-formed but refused content (a secret in a ledger entry)."""

    status_code = 422


class TooManyRequests(DomainError):
    status_code = 429


class BadGateway(DomainError):
    """A service Beacon depends on (the knowledge base) failed."""

    status_code = 502
