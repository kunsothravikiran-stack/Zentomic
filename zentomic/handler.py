"""Dependency-free liveness route for API Gateway proxy integrations."""

import json
import unicodedata
from collections.abc import Mapping
from itertools import islice
from typing import Any

from zentomic import __version__


MAX_EVENT_FIELDS = 64
MAX_EVENT_KEY_BYTES = 128
MAX_EVENT_KEY_CHARACTERS = 128
MAX_METHOD_CHARACTERS = 32
MAX_PATH_CHARACTERS = 2048
MAX_PATH_BYTES = 2048
MAX_PROXY_VERSION_CHARACTERS = 16
_HTTP_TOKEN_CHARACTERS = frozenset(
    "!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
)


def _contains_unsafe_proxy_character(value: str) -> bool:
    """Return whether text contains controls or reserved noncharacters."""
    for character in value:
        codepoint = ord(character)
        if (unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                or 0xFDD0 <= codepoint <= 0xFDEF
                or (codepoint & 0xFFFF) in {0xFFFE, 0xFFFF}):
            return True
    return False


def _valid_proxy_path(value: Any) -> bool:
    """Return whether API Gateway path metadata is inert and bounded."""
    if (type(value) is not str or not value
            or len(value) > MAX_PATH_CHARACTERS
            or _contains_unsafe_proxy_character(value)):
        return False
    try:
        return len(value.encode("utf-8")) <= MAX_PATH_BYTES
    except UnicodeEncodeError:
        return False


def _snapshot_plain_bounded_proxy_container(candidate: Any) -> dict | None:
    """Return a bounded inert proxy snapshot, or None when invalid."""
    if type(candidate) is not dict:
        return None
    # Snapshot each key/value pair together. Besides bounding validation work,
    # this prevents a concurrent direct-invocation adapter from replacing a
    # route value after its key has been accepted. Normal API Gateway decoding
    # still follows the fast exact-dictionary path.
    try:
        entries = tuple(islice(candidate.items(), MAX_EVENT_FIELDS + 1))
    except Exception:
        return None
    if len(entries) > MAX_EVENT_FIELDS:
        return None
    for entry in entries:
        if type(entry) is not tuple or len(entry) != 2:
            return None
        key = entry[0]
        if (type(key) is not str
                or not key
                or len(key) > MAX_EVENT_KEY_CHARACTERS
                # Reject controls, line separators, and reserved noncharacters
                # before route lookup so malformed direct invocations cannot
                # hide or split proxy fields in diagnostics. Visible Unicode
                # extension keys remain valid within the ASCII key byte budget.
                or _contains_unsafe_proxy_character(key)):
            return None
        try:
            if len(key.encode("utf-8")) > MAX_EVENT_KEY_BYTES:
                return None
        except UnicodeEncodeError:
            return None
    return dict(entries)


def _context_request_id(context: Any) -> str | None:
    """Return a bounded Lambda invocation ID when the runtime supplies one."""
    try:
        request_id = getattr(context, "aws_request_id", None)
    except Exception:
        # Correlation metadata is optional. A partial runtime/test adapter must
        # not turn the liveness endpoint into an error before routing begins.
        return None
    if type(request_id) is not str or not request_id or len(request_id) > 128:
        return None
    try:
        request_id.encode("ascii")
    except UnicodeEncodeError:
        return None
    return request_id if all(character.isalnum() or character in "-_"
                             for character in request_id) else None


def _response(
    status: int, payload: dict, *, head: bool = False, empty: bool = False,
    request_id: str | None = None,
    **headers: str,
) -> dict:
    body = json.dumps(payload, separators=(",", ":"))
    response_headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body.encode("utf-8"))),
        "Cache-Control": "no-store",
        # The health payload is fixed public metadata, so simple browser
        # checks may read success and error responses across origins.
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        # If a JSON response is opened as a document, deny executable,
        # embedded, and navigational capabilities in modern browsers.
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox",
        # Require any subresources loaded after accidental browser navigation
        # to opt in explicitly. This completes the browser isolation contract
        # without preventing dashboards from fetching this public resource.
        "Cross-Origin-Embedder-Policy": "require-corp",
        # Isolate a top-level health response from a cross-origin opener.
        "Cross-Origin-Opener-Policy": "same-origin",
        # The public health resource is intentionally readable across origins.
        # State that policy explicitly so cross-origin isolated dashboards can
        # load it without weakening isolation for their other resources.
        "Cross-Origin-Resource-Policy": "cross-origin",
        # API Gateway serves the endpoint over HTTPS. Remember that choice
        # for a year without extending policy to unrelated subdomains.
        # Let cross-origin monitoring dashboards include this public endpoint
        # in Resource Timing without exposing any request or customer data.
        "Timing-Allow-Origin": "*",
        "Strict-Transport-Security": "max-age=31536000",
        # Preserve frame denial for clients that do not enforce CSP.
        "X-Frame-Options": "DENY",
        # The endpoint never needs browser-controlled device capabilities.
        "Permissions-Policy": (
            "accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
            "microphone=(), payment=(), usb=()"
        ),
        # Do not disclose the health endpoint's URL through a Referer
        # header if a browser follows or embeds content from this response.
        "Referrer-Policy": "no-referrer",
        # Keep the operational endpoint out of search results and prevent
        # crawlers from following any content they might infer from it.
        "X-Robots-Tag": "noindex, nofollow",
        "X-Content-Type-Options": "nosniff",
        **headers,
    }
    if request_id is not None:
        response_headers["X-Zentomic-Request-Id"] = request_id
        exposed = response_headers.get("Access-Control-Expose-Headers")
        response_headers["Access-Control-Expose-Headers"] = (
            "X-Zentomic-Request-Id" if exposed is None
            else f"{exposed}, X-Zentomic-Request-Id"
        )
    if empty:
        # No-content responses cannot carry representation metadata. Enforce
        # this in the shared envelope so future callers cannot accidentally
        # advertise a body or override its zero length.
        response_headers.pop("Content-Type", None)
        response_headers["Content-Length"] = "0"
    return {
        "statusCode": status,
        "headers": response_headers,
        "body": "" if head or empty else body,
        "isBase64Encoded": False,
    }


def lambda_handler(event: Mapping[str, Any], context: Any) -> dict:
    """Handle REST v1 or HTTP v2 events without contacting external services."""
    request_id = _context_request_id(context)
    # API Gateway JSON decoding produces plain dictionaries with plain string
    # keys. Reject programmatic Mapping implementations and active key
    # subclasses before invoking ``get`` or dictionary key comparisons.
    event_snapshot = _snapshot_plain_bounded_proxy_container(event)
    if event_snapshot is None:
        return _response(400, {"error": "invalid_request"}, request_id=request_id)

    version = event_snapshot.get("version", "1.0")
    # API Gateway JSON decoding produces exact built-in strings. Reject active
    # subclasses and bound routing metadata before equality checks so malformed
    # direct invocations cannot carry an unbounded proxy discriminator.
    if (type(version) is not str
            or len(version) > MAX_PROXY_VERSION_CHARACTERS):
        return _response(400, {"error": "invalid_request"}, request_id=request_id)
    if version == "2.0":
        request_context = _snapshot_plain_bounded_proxy_container(
            event_snapshot.get("requestContext")
        )
        if request_context is None:
            return _response(400, {"error": "invalid_request"}, request_id=request_id)
        http = _snapshot_plain_bounded_proxy_container(request_context.get("http"))
        if http is None:
            return _response(400, {"error": "invalid_request"}, request_id=request_id)
        method = http.get("method")
        path = event_snapshot.get("rawPath")
    elif version == "1.0":
        method = event_snapshot.get("httpMethod")
        path = event_snapshot.get("path")
    else:
        return _response(400, {"error": "invalid_request"}, request_id=request_id)

    # HTTP methods use the ASCII token grammar. Reject whitespace, controls,
    # separators, and Unicode before route comparison so malformed direct
    # invocations are distinguished from supported but disallowed methods.
    if (type(method) is not str or not method
            or len(method) > MAX_METHOD_CHARACTERS
            or any(character not in _HTTP_TOKEN_CHARACTERS for character in method)):
        return _response(400, {"error": "invalid_request"}, request_id=request_id)
    head = method == "HEAD"
    if not _valid_proxy_path(path):
        return _response(
            400, {"error": "invalid_request"}, head=head, request_id=request_id,
        )
    if path != "/health":
        return _response(404, {"error": "not_found"}, head=head, request_id=request_id)
    if method == "OPTIONS":
        return _response(
            204, {}, empty=True, request_id=request_id, Allow="GET, HEAD, OPTIONS",
            **{
                "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Max-Age": "600",
            },
        )
    if method not in ("GET", "HEAD"):
        return _response(
            405, {"error": "method_not_allowed"}, request_id=request_id,
            Allow="GET, HEAD, OPTIONS",
        )
    return _response(
        200,
        {"status": "ok", "service": "zentomic", "version": __version__},
        head=head,
        request_id=request_id,
        **{
            "Access-Control-Expose-Headers": "X-Zentomic-Version",
            "X-Zentomic-Version": __version__,
        },
    )
