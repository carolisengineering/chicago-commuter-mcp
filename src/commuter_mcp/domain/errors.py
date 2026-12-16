"""Errors a service raises when it cannot answer. The tool registry turns them into error results."""

from collections.abc import Sequence
from typing import ClassVar

from commuter_mcp.domain.model import SourceStamp


class DomainError(Exception):
    kind: ClassVar[str] = "error"

    def __init__(
        self, message: str, candidates: Sequence[str] = (), sources: Sequence[SourceStamp] = ()
    ) -> None:
        super().__init__(message)
        self.message = message
        # A lone string is one candidate, not a sequence of characters.
        self.candidates = (candidates,) if isinstance(candidates, str) else tuple(candidates)
        # The sources the service had read when it raised; empty when it had read none.
        self.sources = tuple(sources)


class NotFound(DomainError):
    """The input names no station, line or train."""

    kind = "not_found"


class Ambiguous(DomainError):
    """The input matches more than one thing; candidates lists them."""

    kind = "ambiguous"


class Unavailable(DomainError):
    """The data needed to answer cannot be had right now."""

    kind = "unavailable"
