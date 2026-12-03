"""Offline validation of Twilio form-webhook signatures."""

import base64
import binascii
import hashlib
import hmac
import unicodedata
from collections.abc import Callable, Sequence
from itertools import islice

from zentomic.authentication import MAX_PUBLIC_URL_BYTES, MAX_SIGNATURE_CHARACTERS
from zentomic.webhook import (
    MAX_BODY_BYTES,
    MAX_FORM_FIELDS,
    _valid_form_field_name,
)


MAX_AUTH_TOKEN_BYTES = 256
MAX_AUTH_TOKENS = 3
MAX_SIGNED_PAYLOAD_BYTES = MAX_PUBLIC_URL_BYTES + MAX_BODY_BYTES


def _auth_token_bytes(auth_token: str) -> bytes:
    """Validate trusted secret configuration without disclosing its value."""
    if (type(auth_token) is not str
            or not auth_token
            or len(auth_token) > MAX_AUTH_TOKEN_BYTES):
        raise ValueError("auth_token must be a nonempty UTF-8 string of at most 256 bytes")
    # Secret-manager copy/paste errors can introduce whitespace or invisible
    # characters that are impossible to diagnose safely without disclosing the
    # token. Reject separators, controls, formatting marks, line separators,
    # surrogates, and permanently reserved noncharacters while preserving
    # visible Unicode token bytes.
    for character in auth_token:
        codepoint = ord(character)
        if (character.isspace()
                or unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                or 0xFDD0 <= codepoint <= 0xFDEF
                or (codepoint & 0xFFFF) in {0xFFFE, 0xFFFF}):
            raise ValueError(
                "auth_token must be a nonempty UTF-8 string of at most 256 bytes"
            )
    try:
        encoded = auth_token.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(
            "auth_token must be a nonempty UTF-8 string of at most 256 bytes"
        ) from None
    if len(encoded) > MAX_AUTH_TOKEN_BYTES:
        raise ValueError("auth_token must be a nonempty UTF-8 string of at most 256 bytes")
    return encoded


def _validate_twilio_signature(
    public_url: str,
    fields: dict[str, str],
    signature: str,
    *,
    token: bytes,
) -> bool:
    """Validate request material with an already checked Auth Token."""
    if (type(public_url) is not str
            or len(public_url) > MAX_PUBLIC_URL_BYTES
            or type(fields) is not dict
            or type(signature) is not str
            or len(signature) != MAX_SIGNATURE_CHARACTERS):
        return False

    try:
        supplied = base64.b64decode(signature, validate=True)
    except (binascii.Error, ValueError):
        return False
    if len(supplied) != hashlib.sha1().digest_size:
        return False
    # ``b64decode`` accepts nonzero padding bits, so multiple text signatures
    # can decode to the same digest. Require Twilio's canonical Base64 form to
    # keep signature values unambiguous for logging and replay controls.
    canonical_signature = base64.b64encode(supplied).decode("ascii")
    if not hmac.compare_digest(signature, canonical_signature):
        return False

    # The transport decoder produces a plain dictionary. Reject custom
    # mappings before invoking their ``items`` extension point so unauthenticated
    # request material cannot execute adapter behavior during verification.
    # A caller can share even a plain dictionary with another thread. Snapshot
    # one bounded prefix before validation so concurrent resizing cannot leak
    # an iteration failure or mix values from later request state.
    try:
        entries = tuple(islice(fields.items(), MAX_FORM_FIELDS + 1))
    except Exception:
        return False
    if len(entries) > MAX_FORM_FIELDS:
        return False
    for entry in entries:
        # ``Mapping.items()`` is an extension point for programmatic adapters.
        # Require the inert pair shape produced by a plain dictionary before
        # unpacking so a hostile iterable cannot execute during validation.
        if type(entry) is not tuple or len(entry) != 2:
            return False
        name, value = entry
        if not _valid_form_field_name(name) or type(value) is not str:
            return False

    try:
        url_bytes = public_url.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if len(url_bytes) > MAX_PUBLIC_URL_BYTES:
        return False

    # Encode and bound every field before sorting. Otherwise sorting attacker-
    # controlled strings could scan an arbitrarily large payload before the
    # byte budget below had a chance to reject it.
    remaining = MAX_SIGNED_PAYLOAD_BYTES - len(url_bytes)
    encoded_entries = []
    field_names = set()
    for name, value in entries:
        encoded_parts = []
        for part in (name, value):
            # UTF-8 uses at least one byte per character. Check the character
            # count first so an oversized untrusted field cannot make the
            # validator allocate an equally oversized encoded copy.
            if len(part) > remaining:
                return False
            try:
                encoded = part.encode("utf-8")
            except UnicodeEncodeError:
                return False
            if len(encoded) > remaining:
                return False
            remaining -= len(encoded)
            encoded_parts.append(encoded)
        # A Mapping cannot normally contain duplicate keys, but a custom
        # adapter can return repeated names from ``items()``. Reject that
        # ambiguous shape after bounding each name so duplicate detection
        # cannot hash attacker-controlled text outside the payload budget.
        if name in field_names:
            return False
        field_names.add(name)
        encoded_entries.append((name, encoded_parts))

    digest = hmac.new(token, digestmod=hashlib.sha1)
    digest.update(url_bytes)
    for _, encoded_parts in sorted(encoded_entries, key=lambda item: item[0]):
        for encoded in encoded_parts:
            digest.update(encoded)

    return hmac.compare_digest(digest.digest(), supplied)


def create_twilio_signature_validator(
    auth_token: str,
    *,
    previous_auth_tokens: Sequence[str] = (),
) -> Callable[[str, dict[str, str], str], bool]:
    """Create a reusable validator from trusted Auth Token configuration.

    Validate and encode the token once during adapter initialization so an
    invalid secret fails as configuration, before any webhook is processed.
    During credential rotation, ``previous_auth_tokens`` may contain up to two
    unique retiring secrets distinct from the current token. The sequence is
    snapshotted with a hard bound before any secret is encoded, so a changing
    or incorrectly sized collection cannot expand the accepted token set.
    Every configured token is checked for every request so timing does not
    reveal which secret matched.
    The returned callable has the signature expected by
    ``authentication.validate_form_event`` and performs no I/O.
    """
    if (not isinstance(previous_auth_tokens, Sequence)
            or isinstance(previous_auth_tokens, (str, bytes))):
        raise ValueError("previous_auth_tokens must contain at most 2 tokens")
    try:
        previous_auth_tokens = tuple(
            islice(previous_auth_tokens, MAX_AUTH_TOKENS)
        )
    except Exception:
        # A custom Sequence may fail while producing or iterating its values.
        # Normalize that adapter behavior into the factory's private,
        # ValueError-only configuration contract.
        raise ValueError(
            "previous_auth_tokens must contain at most 2 tokens"
        ) from None
    if len(previous_auth_tokens) >= MAX_AUTH_TOKENS:
        raise ValueError("previous_auth_tokens must contain at most 2 tokens")
    tokens = (
        _auth_token_bytes(auth_token),
        *(_auth_token_bytes(value) for value in previous_auth_tokens),
    )
    if len(set(tokens)) != len(tokens):
        raise ValueError("auth_token and previous_auth_tokens must be unique")

    def validator(
        public_url: str, fields: dict[str, str], signature: str,
    ) -> bool:
        valid = False
        # Always check every configured token so request timing does not reveal
        # whether a callback used the current or a previous rotation secret.
        for token in tokens:
            valid |= _validate_twilio_signature(
                public_url, fields, signature, token=token,
            )
        return valid

    return validator


def validate_twilio_signature(
    public_url: str,
    fields: dict[str, str],
    signature: str,
    *,
    auth_token: str,
) -> bool:
    """Validate one URL-encoded Twilio webhook with constant-time comparison.

    ``public_url`` must be the exact externally configured URL, including its
    original query string. ``fields`` must include every decoded POST field.
    Pass the Auth Token from trusted secret configuration, never request data.

    Invalid request material returns ``False``. Invalid trusted Auth Token
    configuration raises ``ValueError``. This helper performs no I/O, secret
    lookup, replay protection, workspace authorization, or callback routing.
    For repeated validation, prefer ``create_twilio_signature_validator`` so
    trusted configuration is checked and encoded once during initialization.
    """
    return _validate_twilio_signature(
        public_url, fields, signature, token=_auth_token_bytes(auth_token),
    )
