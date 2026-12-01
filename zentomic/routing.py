"""Pure single-symbol IVR menu routing, without telephony or persistence."""

from collections.abc import Mapping
from itertools import islice
import unicodedata


DTMF_SYMBOLS = "0123456789*#"
MAX_DTMF_ROUTES = len(DTMF_SYMBOLS)
MAX_TARGET_IDENTIFIER_BYTES = 256


def _valid_target(value: object) -> bool:
    """Reject oversized, invisible, or reserved target identifiers."""
    # Target identifiers originate in trusted configuration, but requiring an
    # exact built-in string keeps a programmatic adapter from executing
    # overridden length, whitespace, or encoding behavior during validation.
    # UTF-8 uses at least one byte per character. Bound work before stripping
    # or encoding so an accidentally huge trusted value is rejected cheaply.
    if (type(value) is not str or len(value) > MAX_TARGET_IDENTIFIER_BYTES
            or not value.strip()):
        return False
    # Targets can appear in logs, persistence keys, and operational tooling.
    # Keep opaque visible Unicode unchanged, but reject characters that can
    # hide, split, or reorder an identifier as well as code points Unicode
    # permanently reserves for internal use.
    for character in value:
        codepoint = ord(character)
        if (unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                or 0xFDD0 <= codepoint <= 0xFDEF
                or (codepoint & 0xFFFF) in {0xFFFE, 0xFFFF}):
            return False
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return len(encoded) <= MAX_TARGET_IDENTIFIER_BYTES


def _snapshot_dtmf_routes(routes: Mapping[str, str]) -> dict[str, str]:
    """Copy at most one keypad menu without unbounded iteration."""
    if not isinstance(routes, Mapping):
        raise ValueError("routes must be a mapping")
    # JSON configuration decoding produces a plain dictionary. Snapshot its
    # key/value pairs together so a concurrent value replacement cannot make
    # the returned menu combine keys from one state with values from another.
    # Keep the generic Mapping path below for read-only and programmatic
    # adapters whose iteration contract exposes keys rather than items.
    if type(routes) is dict:
        try:
            entries = tuple(islice(routes.items(), MAX_DTMF_ROUTES + 1))
        except Exception:
            raise ValueError("routes could not be read") from None
        if len(entries) > MAX_DTMF_ROUTES:
            raise ValueError("routes must contain at most 12 entries")
        if any(
            type(entry) is not tuple or len(entry) != 2
            or type(entry[0]) is not str or len(entry[0]) != 1
            or entry[0] not in DTMF_SYMBOLS
            for entry in entries
        ):
            raise ValueError("route keys must be single DTMF symbols")
        return dict(entries)
    # There are only twelve valid DTMF symbol keys. Read one extra key before
    # copying values so an invalid, unexpectedly large mapping is rejected
    # without allocating or iterating over all of it.
    try:
        keys = tuple(islice(routes, MAX_DTMF_ROUTES + 1))
    except Exception:
        raise ValueError("routes could not be read") from None
    if len(keys) > MAX_DTMF_ROUTES:
        raise ValueError("routes must contain at most 12 entries")
    # Validate keys before looking up values. Custom Mapping adapters can emit
    # active string subclasses whose hashing or comparison executes code; JSON
    # configuration decoding can only produce inert built-in strings.
    if any(type(key) is not str or len(key) != 1 or key not in DTMF_SYMBOLS
           for key in keys):
        raise ValueError("route keys must be single DTMF symbols")
    if len(set(keys)) != len(keys):
        raise ValueError("route keys must be unique DTMF symbols")
    try:
        return {key: routes[key] for key in keys}
    except Exception:
        raise ValueError("route values could not be read") from None


def resolve_dtmf(
    digits: str | None,
    routes: Mapping[str, str],
    *,
    fallback_target: str,
) -> str:
    """Resolve one standard DTMF symbol to an opaque workspace-local target.

    Missing, malformed, or unmapped input returns the configured fallback.
    Configuration errors raise ValueError, even when the input would fall back.
    Targets must be visibly representable UTF-8 and are returned unchanged,
    not repaired or normalized; they are not phone numbers to
    dial. Callers must authorize and resolve them within the current workspace.
    This function never mutates the menu, logs inputs, or contacts services.
    """
    if not _valid_target(fallback_target):
        raise ValueError("fallback_target must be a nonblank UTF-8 string of at most 256 bytes")

    # Snapshot the caller's menu and validate every entry before routing.
    menu = _snapshot_dtmf_routes(routes)
    for digit, target in menu.items():
        if type(digit) is not str or len(digit) != 1 or digit not in DTMF_SYMBOLS:
            raise ValueError("route keys must be single DTMF symbols")
        if not _valid_target(target):
            raise ValueError("route targets must be nonblank UTF-8 strings of at most 256 bytes")

    if type(digits) is not str or len(digits) != 1 or digits not in DTMF_SYMBOLS:
        return fallback_target
    return menu.get(digits, fallback_target)
