"""Process-local lifecycle storage for offline adapter development, not Lambda."""

from dataclasses import dataclass
from threading import Lock
from typing import Protocol
import unicodedata

from zentomic.call_status import advance_call_status, is_terminal_call_status


MAX_STATUS_IDENTIFIER_BYTES = 256
MAX_STATUS_REVISION = 10**38 - 1
_IDENTIFIER_ERROR = (
    "status identifiers must be nonblank UTF-8 strings of at most 256 bytes"
)


@dataclass(frozen=True)
class CallStatusSnapshot:
    """Immutable observation and revision; zero means no stored observation."""

    status: str | None = None
    revision: int = 0


class StatusConflictError(ValueError):
    """The caller must reload state and recompute against the latest revision."""


class StatusCapacityError(ValueError):
    """A new call cannot be stored without exceeding this instance's limit."""


class CallStatusStore(Protocol):
    """Minimal conditional lifecycle boundary supplied by an adapter."""

    def load(self, workspace_id: str, call_sid: str) -> CallStatusSnapshot:
        """Return the current exact snapshot for a trusted workspace/call key."""

    def observe(
        self, workspace_id: str, call_sid: str, incoming_status: str,
        *, expected_revision: int,
    ) -> CallStatusSnapshot:
        """Conditionally apply one monotonic observation."""


def _key(workspace_id: str, call_sid: str) -> tuple[str, str]:
    for value in (workspace_id, call_sid):
        # UTF-8 needs at least one byte per character. Reject long inputs before
        # stripping or encoding to avoid an allocation proportional to input size.
        if (type(value) is not str or len(value) > MAX_STATUS_IDENTIFIER_BYTES
                or not value.strip()):
            raise ValueError(_IDENTIFIER_ERROR)
        # Status keys can enter persistence, logs, and operational tooling.
        # Preserve visible Unicode exactly, but reject characters that can
        # hide, split, or reorder an identifier and permanently reserved
        # noncharacters that cannot be safely interchanged between services.
        for character in value:
            codepoint = ord(character)
            if (unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                    or 0xFDD0 <= codepoint <= 0xFDEF
                    or (codepoint & 0xFFFF) in {0xFFFE, 0xFFFF}):
                raise ValueError(_IDENTIFIER_ERROR)
        try:
            encoded = value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(_IDENTIFIER_ERROR) from None
        if len(encoded) > MAX_STATUS_IDENTIFIER_BYTES:
            raise ValueError(_IDENTIFIER_ERROR)
    # Preserve exact opaque identifiers; concatenating could alias distinct keys.
    return workspace_id, call_sid


class InMemoryCallStatusStore:
    """Thread-safe test double for conditional, workspace/call-scoped writes.

    Authenticate, authorize the workspace, and bind the account/call before
    passing an observation here. This store does none of those checks. It only
    holds lifecycle status, not voice steps, deadlines, budgets or claims.

    The lock coordinates threads sharing this instance, not separate processes
    or Lambda invocations. State is not durable or TTL bounded; max_entries
    limits stored workspace/call pairs without eviction. Create short-lived
    instances for synthetic local tests only. Each identifier is limited to
    256 UTF-8 bytes; this is not a total Python memory bound. No network,
    files, credentials, SDKs, callback deduplication or side effects are used.
    """

    def __init__(self, *, max_entries: int = 1000) -> None:
        if type(max_entries) is not int or max_entries < 1:
            raise ValueError("max_entries must be a positive integer")
        self._max_entries = max_entries
        self._states: dict[tuple[str, str], CallStatusSnapshot] = {}
        self._lock = Lock()

    def load(self, workspace_id: str, call_sid: str) -> CallStatusSnapshot:
        """Return an immutable snapshot; reading a missing key does not store it."""
        key = _key(workspace_id, call_sid)
        with self._lock:
            return self._states.get(key, CallStatusSnapshot())

    def observe(
        self, workspace_id: str, call_sid: str, incoming_status: str,
        *, expected_revision: int,
    ) -> CallStatusSnapshot:
        """Apply the monotonic policy only if the loaded revision still matches.

        A changed status increments once; duplicate/delayed observations keep
        the revision. A stale revision conflicts even for a no-op. Reload and
        recompute on conflict, never blindly overwrite or reset the revision.
        Success (including a terminal snapshot) does not authorize cleanup.
        At capacity, new keys raise StatusCapacityError; existing keys retain
        normal revision/transition semantics. Never evict terminal observations.
        Revisions share the durable adapter's ``10**38 - 1`` ceiling so this
        test double cannot approve state that DynamoDB would reject.
        """
        key = _key(workspace_id, call_sid)
        if (type(expected_revision) is not int
                or not 0 <= expected_revision <= MAX_STATUS_REVISION):
            raise ValueError(
                "expected_revision must be an integer from 0 to 10**38 - 1"
            )
        is_terminal_call_status(incoming_status)
        with self._lock:
            current = self._states.get(key, CallStatusSnapshot())
            if current.revision != expected_revision:
                raise StatusConflictError("call status revision conflict")
            status = advance_call_status(current.status, incoming_status)
            if status == current.status:
                return current
            if current.revision == MAX_STATUS_REVISION:
                raise ValueError("call status revision limit reached")
            if key not in self._states and len(self._states) >= self._max_entries:
                raise StatusCapacityError("call status capacity reached")
            updated = CallStatusSnapshot(status, current.revision + 1)
            self._states[key] = updated
            return updated
