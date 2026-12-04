"""Dependency-injected signature gate for future form webhook adapters."""

import re
import unicodedata
from collections.abc import Callable, Mapping
from itertools import islice
from typing import Any
from urllib.parse import urlsplit

from zentomic.webhook_event import (
    MAX_HEADER_FIELDS,
    MAX_PROXY_VERSION_CHARACTERS,
    _snapshot_plain_dictionary,
    _valid_header_name,
    parse_form_event,
)


SignatureValidator = Callable[[str, dict[str, str], str], bool]
MAX_CALL_IDENTIFIER_BYTES = 256
MAX_PUBLIC_URL_BYTES = 4096
MAX_SIGNATURE_CHARACTERS = 28
_SIGNATURE = re.compile(r"[A-Za-z0-9+/]{27}=")
_INVALID_URL_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _signature_header(event: Mapping[str, Any]) -> str:
    # Transport parsing snapshots the event, but the caller retains the
    # original mutable dictionary. Take a fresh bounded snapshot for this
    # authentication phase so proxy version and both header containers come
    # from one state instead of separate reads that concurrent mutation could
    # mix. Nested header dictionaries are independently snapshotted below.
    if type(event) is not dict:
        raise ValueError("event must be a plain dictionary")
    event_snapshot = _snapshot_plain_dictionary(event, "event")
    version = event_snapshot.get("version", "1.0")
    # Transport validation happened before this fresh snapshot. Reapply the
    # inert version boundary so concurrent mutation cannot execute a string
    # subclass comparison or make the signature scan interpret a different
    # proxy shape from unchecked state.
    if (type(version) is not str
            or len(version) > MAX_PROXY_VERSION_CHARACTERS
            or version not in {"1.0", "2.0"}):
        raise ValueError("unsupported proxy event version")
    values = []
    for key in ("headers", "multiValueHeaders"):
        headers = event_snapshot.get(key)
        if headers is None:
            continue
        # Transport validation accepts only inert built-in dictionaries. The
        # event is mutable, so enforce the same boundary again before calling
        # ``items``: another thread or adapter hook must not swap in a Mapping
        # whose iteration executes application code after body parsing.
        if type(headers) is not dict:
            raise ValueError("headers must be a plain dictionary")
        # Transport validation precedes this gate, but the mutable event can
        # hold a different header collection on the next read. Reapply the
        # same bounds before scanning for the signature.
        try:
            entries = tuple(islice(headers.items(), MAX_HEADER_FIELDS + 1))
        except Exception:
            raise ValueError("signature header collection could not be read") from None
        if len(entries) > MAX_HEADER_FIELDS:
            raise ValueError("header collection exceeds size limit")
        matches = []
        for entry in entries:
            # Requiring a built-in tuple avoids invoking arbitrary iteration
            # while rescanning a caller-controlled Mapping implementation.
            if type(entry) is not tuple or len(entry) != 2:
                raise ValueError(
                    "signature header collection contains an invalid entry"
                )
            name, value = entry
            if type(name) is not str:
                raise ValueError("signature header name must be a plain string")
            if not _valid_header_name(name):
                raise ValueError(
                    "signature header name must be a bounded HTTP token"
                )
            if name.lower() == "x-twilio-signature":
                matches.append(value)
        if len(matches) > 1:
            raise ValueError("webhook signature must be unambiguous")
        if not matches:
            continue
        value = matches[0]
        if key == "multiValueHeaders":
            if version == "2.0" or type(value) is not list:
                raise ValueError("webhook signature must have exactly one value")
            # API Gateway JSON decoding yields a plain list, but another thread
            # can still resize it between a separate length check and indexing.
            # Snapshot a bounded prefix so duplicate values cannot disappear
            # from the ambiguity check and an emptying list cannot leak
            # ``IndexError`` before authentication.
            try:
                signature_values = tuple(islice(value, 2))
            except Exception:
                raise ValueError("webhook signature values could not be read") from None
            if len(signature_values) != 1:
                raise ValueError("webhook signature must have exactly one value")
            value = signature_values[0]
        # A Twilio HMAC-SHA1 signature is exactly 28 base64 characters. Bound
        # an untrusted header before regular-expression matching so callers of
        # this helper cannot make validation scan an arbitrarily large value.
        if (type(value) is not str
                or len(value) > MAX_SIGNATURE_CHARACTERS
                or not _SIGNATURE.fullmatch(value)):
            raise ValueError("invalid webhook signature header")
        values.append(value)
    if not values or any(value != values[0] for value in values):
        raise ValueError("webhook signature is missing or conflicting")
    return values[0]


def validate_form_event(
    event: Mapping[str, Any], *, public_url: str, validator: SignatureValidator,
) -> dict[str, str]:
    """Return decoded fields only after a trusted validator explicitly succeeds.

    Inject a bound Twilio SDK RequestValidator.validate method configured with
    the expected account's auth token, never a callback supplied by the caller.
    public_url must be the exact externally configured HTTPS callback URL,
    including its original query string, not a URL built from request headers.
    Reject malformed percent escapes; never decode or repair the signed URL.
    No cryptography, SDK setup, token lookup, or routing is implemented here.
    This gate does not prevent replay or authorize workspace/session access.
    """
    if (type(public_url) is not str
            or len(public_url) > MAX_PUBLIC_URL_BYTES):
        raise ValueError("public_url must be a configured HTTPS callback URL")
    try:
        # urlsplit accepts lone surrogates, but SDK signature encoding cannot.
        # Validate without normalizing or repairing the signed URL.
        encoded_url = public_url.encode("utf-8")
        if len(encoded_url) > MAX_PUBLIC_URL_BYTES:
            raise ValueError("public URL exceeds size limit")
        if (any(
                char.isspace()
                or unicodedata.category(char) in {"Cc", "Cf", "Cs"}
                or 0xFDD0 <= ord(char) <= 0xFDEF
                or (ord(char) & 0xFFFF) in {0xFFFE, 0xFFFF}
                for char in public_url
            )
                or _INVALID_URL_ESCAPE.search(public_url)):
            raise ValueError("invalid public URL characters")
        url = urlsplit(public_url)
        valid_url = (url.scheme == "https" and bool(url.hostname)
                     and url.username is None and url.password is None
                     and not url.fragment and "#" not in public_url)
        url.port  # Reject malformed/out-of-range ports without rewriting the URL.
    except ValueError:
        valid_url = False
    if not valid_url:
        raise ValueError("public_url must be a configured HTTPS callback URL")
    if not callable(validator):
        raise ValueError("validator must be a trusted callable")

    fields = parse_form_event(event)
    signature = _signature_header(event)
    try:
        # A defensive copy prevents the injected dependency from changing the
        # fields subsequently consumed by routing or workspace authorization.
        valid = validator(public_url, dict(fields), signature)
    except Exception:
        raise ValueError("webhook signature validation failed") from None
    if valid is not True:
        raise ValueError("webhook signature validation failed")
    return fields


def validate_call_event(
    event: Mapping[str, Any], *, public_url: str, validator: SignatureValidator,
    expected_account_sid: str, expected_call_sid: str,
) -> dict[str, str]:
    """Bind authenticated form fields to a previously selected call session.

    Expected identifiers must come from trusted, workspace-scoped session
    state, never from this callback's fields or query parameters. Identifiers
    are opaque, nonblank UTF-8 encodable strings matched exactly, without
    normalization. Reject invalid trusted identifiers before authentication;
    a lone surrogate cannot match a successfully decoded UTF-8 form field.
    This does not load/authorize sessions or prevent callback replay.
    """
    for expected in (expected_account_sid, expected_call_sid):
        # UTF-8 uses at least one byte per character. Reject clearly oversized
        # trusted state before scanning or encoding it.
        if (type(expected) is not str
                or len(expected) > MAX_CALL_IDENTIFIER_BYTES):
            raise ValueError(
                "expected call identifiers must be nonblank UTF-8 strings "
                "of at most 256 bytes"
            )
        if not expected.strip():
            raise ValueError("expected call identifiers must be nonblank strings")
        # Control and formatting characters can make trusted session keys
        # ambiguous in logs and structured diagnostics. Provider identifiers
        # are opaque, but they must still remain visibly representable.
        if any(
            unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"}
            for char in expected
        ):
            raise ValueError(
                "expected call identifiers must not contain invisible controls"
            )
        # Unicode permanently reserves noncharacters for internal use. Reject
        # them in trusted session state so identifiers remain safe to compare,
        # persist, and include in structured diagnostics across services.
        if any(
            0xFDD0 <= ord(char) <= 0xFDEF
            or (ord(char) & 0xFFFF) in {0xFFFE, 0xFFFF}
            for char in expected
        ):
            raise ValueError(
                "expected call identifiers must not contain Unicode noncharacters"
            )
        try:
            encoded = expected.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("expected call identifiers must be UTF-8 encodable strings") from None
        if len(encoded) > MAX_CALL_IDENTIFIER_BYTES:
            raise ValueError(
                "expected call identifiers must be nonblank UTF-8 strings "
                "of at most 256 bytes"
            )

    fields = validate_form_event(event, public_url=public_url, validator=validator)
    if (fields.get("AccountSid") != expected_account_sid
            or fields.get("CallSid") != expected_call_sid):
        raise ValueError("webhook does not match the expected call session")
    return fields
