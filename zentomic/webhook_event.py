"""Offline transport validation for API Gateway form webhook events."""

import re
import unicodedata
from collections.abc import Mapping
from itertools import islice
from typing import Any

from zentomic.webhook import parse_form_body


_FORM_CONTENT_TYPE = re.compile(
    r'application/x-www-form-urlencoded(?:[ \t]*;[ \t]*charset=(?:utf-8|"utf-8"))?',
    re.IGNORECASE | re.ASCII,
)
_HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+", re.ASCII)
MAX_CONTENT_TYPE_CHARACTERS = 128
MAX_HEADER_FIELDS = 128
MAX_HEADER_NAME_CHARACTERS = 128
MAX_EVENT_FIELDS = 64
MAX_EVENT_KEY_BYTES = 128
MAX_EVENT_KEY_CHARACTERS = 128
MAX_METHOD_CHARACTERS = 32
MAX_PROXY_VERSION_CHARACTERS = 16


def _valid_header_name(value: object) -> bool:
    """Return whether value is an inert, bounded HTTP field name."""
    return (type(value) is str
            and len(value) <= MAX_HEADER_NAME_CHARACTERS
            and _HEADER_NAME.fullmatch(value) is not None)


def _content_type(headers: Any, *, multiple: bool = False) -> str | None:
    if headers is None:
        return None
    # API Gateway JSON decoding produces an inert built-in dictionary. Reject
    # programmatic mappings before invoking their length or iteration hooks at
    # this unauthenticated boundary.
    if type(headers) is not dict:
        raise ValueError("headers must be a plain dictionary")
    # Snapshot only the bounded prefix. A plain dictionary can still be
    # mutated by another thread between a separate length check and iteration;
    # that race must neither bypass the work limit nor leak RuntimeError.
    try:
        entries = tuple(islice(headers.items(), MAX_HEADER_FIELDS + 1))
    except Exception:
        raise ValueError("header collection could not be read") from None
    if len(entries) > MAX_HEADER_FIELDS:
        raise ValueError("header collection exceeds size limit")
    values = []
    for entry in entries:
        if type(entry) is not tuple or len(entry) != 2:
            raise ValueError("header collection contains an invalid entry")
        name, value = entry
        # Only inert built-in primitives may cross this unauthenticated
        # boundary. Subclasses can override length, case folding, trimming,
        # indexing, or other operations performed below.
        if type(name) is not str:
            raise ValueError("header name must be a plain string")
        # HTTP field names use the ASCII token grammar. Reject whitespace,
        # controls, separators, and Unicode before case folding or comparing
        # names so malformed direct Lambda events cannot introduce ambiguous
        # structural keys at this unauthenticated boundary.
        if not _valid_header_name(name):
            raise ValueError("header name must be a bounded HTTP token")
        if name.lower() == "content-type":
            values.append(value)
    if not values:
        return None
    if len(values) != 1:
        raise ValueError("content type must be unambiguous")
    value = values[0]
    if multiple:
        if type(value) is not list:
            raise ValueError("content type must have exactly one value")
        # API Gateway JSON decoding yields a plain list, but another thread can
        # still resize it between a separate length check and indexing. Take a
        # bounded snapshot so a concurrent change cannot leak IndexError or
        # let a duplicate value bypass the ambiguity check.
        try:
            multiple_values = tuple(islice(value, 2))
        except Exception:
            raise ValueError("content type values could not be read") from None
        if len(multiple_values) != 1:
            raise ValueError("content type must have exactly one value")
        value = multiple_values[0]
    # Bound work before trimming or matching an untrusted header value. Every
    # accepted media type is ASCII, so a character limit also bounds its bytes.
    if (type(value) is not str or len(value) > MAX_CONTENT_TYPE_CHARACTERS
            or not _FORM_CONTENT_TYPE.fullmatch(value.strip(" \t"))):
        raise ValueError("content type must be a UTF-8 URL-encoded form")
    return value


def _snapshot_plain_dictionary(
    candidate: dict[Any, Any], label: str,
) -> dict[str, Any]:
    """Return a bounded, inert snapshot of a proxy event container."""
    # A plain dictionary can still be mutated by another thread. Snapshot only
    # the bounded prefix so growth between a separate length check and item
    # iteration cannot bypass the field limit or leak ``RuntimeError``. Keeping
    # the values in the same snapshot also prevents later lookups from mixing
    # fields from different concurrent states of the container.
    try:
        entries = tuple(islice(candidate.items(), MAX_EVENT_FIELDS + 1))
    except Exception:
        raise ValueError(f"{label} could not be read") from None
    if len(entries) > MAX_EVENT_FIELDS:
        raise ValueError(f"{label} exceeds field limit")
    for entry in entries:
        if type(entry) is not tuple or len(entry) != 2:
            raise ValueError(f"{label} contains an invalid entry")
        key, _ = entry
        if type(key) is not str:
            raise ValueError(f"{label} keys must be plain strings")
        if not key:
            raise ValueError(f"{label} keys must not be empty")
        if len(key) > MAX_EVENT_KEY_CHARACTERS:
            raise ValueError(f"{label} key exceeds size limit")
        # Invisible controls and Unicode line separators can make unknown proxy
        # fields appear identical to trusted structural keys or split one field
        # across log lines. Preserve visible Unicode extension keys, but reject
        # controls, formatting marks, surrogates, and line separators before
        # any downstream lookup.
        if any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
            for char in key
        ):
            raise ValueError(f"{label} key contains an invisible control")
        if any(
            0xFDD0 <= ord(char) <= 0xFDEF
            or (ord(char) & 0xFFFF) in {0xFFFE, 0xFFFF}
            for char in key
        ):
            raise ValueError(f"{label} key contains a Unicode noncharacter")
        # Keep multibyte extension keys inside the same request-work budget as
        # ASCII keys. Encoding after the character checks also fails closed if
        # a future unsafe-character policy accidentally permits a surrogate.
        try:
            if len(key.encode("utf-8")) > MAX_EVENT_KEY_BYTES:
                raise ValueError(f"{label} key exceeds UTF-8 byte limit")
        except UnicodeEncodeError as error:
            raise ValueError(f"{label} key is not valid UTF-8") from error
    return dict(entries)


def parse_form_event(event: Mapping[str, Any]) -> dict[str, str]:
    """Validate POST/form transport and decode a v1 or v2 proxy body.

    This does not authenticate input, select a route, or consume an attempt.
    Retain the unchanged original event for subsequent signature validation.
    Invalid transport raises ValueError without reflecting request contents.
    """
    # JSON decoding produces plain dictionaries and strings. Requiring those
    # inert primitives keeps unauthenticated request objects from executing
    # overridden ``get`` or comparison methods inside this trust boundary.
    if type(event) is not dict:
        raise ValueError("event must be a plain dictionary")
    event_snapshot = _snapshot_plain_dictionary(event, "event")
    version = event_snapshot.get("version", "1.0")
    if (type(version) is not str
            or len(version) > MAX_PROXY_VERSION_CHARACTERS):
        raise ValueError("unsupported proxy event version")
    if version == "1.0":
        method = event_snapshot.get("httpMethod")
    elif version == "2.0":
        context = event_snapshot.get("requestContext")
        if type(context) is not dict:
            raise ValueError("v2 request context must be a plain dictionary")
        context_snapshot = _snapshot_plain_dictionary(
            context, "v2 request context",
        )
        http = context_snapshot.get("http")
        if type(http) is not dict:
            raise ValueError("v2 HTTP context must be a plain dictionary")
        http_snapshot = _snapshot_plain_dictionary(http, "v2 HTTP context")
        method = http_snapshot.get("method")
    else:
        raise ValueError("unsupported proxy event version")
    if (type(method) is not str or len(method) > MAX_METHOD_CHARACTERS
            or method != "POST"):
        raise ValueError("form webhook requires POST")

    single = _content_type(event_snapshot.get("headers"))
    multiple = _content_type(
        event_snapshot.get("multiValueHeaders"), multiple=True,
    )
    # REST v1 mirrors a header in both maps. Accept that exact mirror, not
    # conflicting values or duplicate Content-Type fields. V2 joins duplicates
    # with commas, which the media-type allowlist rejects.
    if single is None and multiple is None:
        raise ValueError("content type is required")
    if single is not None and multiple is not None and single != multiple:
        raise ValueError("content type headers disagree")
    if version == "2.0" and multiple is not None:
        raise ValueError("v2 content type must use headers")

    return parse_form_body(
        event_snapshot.get("body"),
        is_base64_encoded=event_snapshot.get("isBase64Encoded", False),
    )
