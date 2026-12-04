"""Synthetic signature-gate tests; no SDK, credentials, or network required."""

import base64
import copy
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from itertools import islice as real_islice
from unittest.mock import Mock, patch

from zentomic.authentication import (
    MAX_PUBLIC_URL_BYTES,
    MAX_SIGNATURE_CHARACTERS,
    validate_form_event,
)
from zentomic.webhook_event import MAX_HEADER_FIELDS, MAX_HEADER_NAME_CHARACTERS


URL = "https://example.invalid/voice/menu?first=%2F&second=2"
SIGNATURE = "A" * 27 + "="  # Shape-only fixture, not a valid Twilio signature.


def event(version="1.0"):
    result = {
        "version": version,
        "headers": {"Content-Type": "application/x-www-form-urlencoded",
                    "X-Twilio-Signature": SIGNATURE},
        "body": "Digits=1&Unknown=+value+&Empty=&Unicode=%C3%A9",
    }
    if version == "2.0":
        result["requestContext"] = {"http": {"method": "POST"}}
    else:
        result["httpMethod"] = "POST"
    return result


class AuthenticationTests(unittest.TestCase):
    def test_all_fields_and_exact_url_reach_validator(self):
        expected = {"Digits": "1", "Unknown": " value ", "Empty": "", "Unicode": "é"}
        for version in ("1.0", "2.0"):
            for encoded in (False, True):
                candidate = event(version)
                candidate["isBase64Encoded"] = encoded
                if encoded:
                    candidate["body"] = base64.b64encode(candidate["body"].encode()).decode()
                validator = Mock(return_value=True)
                with self.subTest(version=version, encoded=encoded):
                    self.assertEqual(validate_form_event(candidate, public_url=URL, validator=validator), expected)
                    validator.assert_called_once_with(URL, expected, SIGNATURE)

    def test_v1_signature_mirror_multivalue_only_and_omitted_version(self):
        for mirrored in (False, True):
            candidate = event()
            del candidate["version"]
            candidate["multiValueHeaders"] = {"x-twilio-signature": [SIGNATURE]}
            if not mirrored:
                del candidate["headers"]["X-Twilio-Signature"]
            validator = Mock(return_value=True)
            self.assertEqual(validate_form_event(candidate, public_url=URL, validator=validator)["Digits"], "1")

    def test_header_names_are_case_insensitive(self):
        candidate = event()
        candidate["headers"]["x-TwIlIo-SiGnAtUrE"] = candidate["headers"].pop("X-Twilio-Signature")
        validate_form_event(candidate, public_url=URL, validator=Mock(return_value=True))

    def test_signature_rescan_rejects_mutated_invalid_header_names(self):
        invalid_names = ("", " X-Test", "X Test", "X\tTest", "X:Test",
                         "Tést", "X\x00Test", "X\x7fTest")
        for name in invalid_names:
            candidate = event()
            validator = Mock(return_value=True)

            def mutate_headers(_event, invalid_name=name):
                candidate["headers"][invalid_name] = "synthetic-private-marker"
                return {"Digits": "1"}

            with self.subTest(name=ascii(name)), patch(
                "zentomic.authentication.parse_form_event",
                side_effect=mutate_headers,
            ), self.assertRaisesRegex(
                ValueError,
                "^signature header name must be a bounded HTTP token$",
            ) as caught:
                validate_form_event(
                    candidate, public_url=URL, validator=validator,
                )
            validator.assert_not_called()
            self.assertNotIn("synthetic-private-marker", str(caught.exception))

    def test_signature_rescan_rejects_mutated_active_header_mapping(self):
        class ActiveHeaders(dict):
            touched = False

            def items(self):
                self.touched = True
                raise AssertionError("active header iteration must not run")

        for key in ("headers", "multiValueHeaders"):
            candidate = event()
            active = ActiveHeaders(candidate["headers"])
            validator = Mock(return_value=True)

            def mutate_headers(_event, field=key, replacement=active):
                candidate[field] = replacement
                return {"Digits": "1"}

            with self.subTest(key=key), patch(
                "zentomic.authentication.parse_form_event",
                side_effect=mutate_headers,
            ), self.assertRaisesRegex(
                ValueError,
                "^headers must be a plain dictionary$",
            ):
                validate_form_event(
                    candidate, public_url=URL, validator=validator,
                )
            validator.assert_not_called()
            self.assertFalse(active.touched)

    def test_signature_rescan_rejects_mutated_active_proxy_version(self):
        class ActiveVersion(str):
            touched = False

            def __len__(self):
                self.touched = True
                raise AssertionError("active proxy version length must not run")

            def __eq__(self, other):
                self.touched = True
                raise AssertionError("active proxy version comparison must not run")

            __hash__ = str.__hash__

        candidate = event()
        active = ActiveVersion("1.0")
        validator = Mock(return_value=True)

        def mutate_version(_event):
            candidate["version"] = active
            return {"Digits": "1"}

        with patch(
            "zentomic.authentication.parse_form_event",
            side_effect=mutate_version,
        ), self.assertRaisesRegex(
            ValueError,
            "^unsupported proxy event version$",
        ):
            validate_form_event(
                candidate, public_url=URL, validator=validator,
            )
        validator.assert_not_called()
        self.assertFalse(active.touched)

    def test_invalid_or_missing_signature_never_reaches_validator(self):
        for value in (None, [], True, "", "synthetic", "é" * 28, SIGNATURE + " ",
                      SIGNATURE + "," + SIGNATURE, "A" * 10000):
            candidate = event()
            candidate["headers"]["X-Twilio-Signature"] = value
            self.assert_rejected_before_validator(candidate)
        candidate = event()
        del candidate["headers"]["X-Twilio-Signature"]
        self.assert_rejected_before_validator(candidate)

    def test_signature_length_limit_precedes_pattern_matching(self):
        self.assertEqual(len(SIGNATURE), MAX_SIGNATURE_CHARACTERS)
        validate_form_event(event(), public_url=URL, validator=Mock(return_value=True))

        oversized = "A" * (MAX_SIGNATURE_CHARACTERS + 1)
        candidate = event()
        candidate["headers"]["X-Twilio-Signature"] = oversized
        pattern = Mock(side_effect=AssertionError("oversized signature must not be matched"))
        with patch("zentomic.authentication._SIGNATURE", pattern):
            self.assert_rejected_before_validator(candidate)
        pattern.fullmatch.assert_not_called()

    def test_active_event_cannot_change_headers_between_validation_steps(self):
        class ChangingEvent(dict):
            def __init__(self):
                super().__init__(event())
                self.header_reads = 0

            def get(self, key, default=None):
                if key == "headers":
                    self.header_reads += 1
                return super().get(key, default)

        candidate = ChangingEvent()
        validator = Mock(return_value=True)
        with self.assertRaisesRegex(ValueError, "^event must be a plain dictionary$"):
            validate_form_event(candidate, public_url=URL, validator=validator)
        validator.assert_not_called()
        self.assertEqual(candidate.header_reads, 0)

    def test_active_header_mappings_are_rejected_before_validation(self):
        class ActiveHeaders(dict):
            touched = False

            def __len__(self):
                self.touched = True
                raise AssertionError("active header length must not run")

            def items(self):
                self.touched = True
                raise AssertionError("active header iteration must not run")

        candidates = []
        for key in ("headers", "multiValueHeaders"):
            candidate = event()
            if key == "multiValueHeaders":
                candidate["headers"] = {
                    "Content-Type": "application/x-www-form-urlencoded",
                }
                value = {"X-Twilio-Signature": [SIGNATURE]}
            else:
                value = candidate["headers"]
            candidate[key] = ActiveHeaders(value)
            candidates.append((key, candidate))

        for key, candidate in candidates:
            validator = Mock(return_value=True)
            with self.subTest(key=key), self.assertRaisesRegex(
                ValueError, "^headers must be a plain dictionary$",
            ):
                validate_form_event(candidate, public_url=URL, validator=validator)
            validator.assert_not_called()
            self.assertFalse(candidate[key].touched)

    def test_active_signature_primitives_are_rejected_without_overrides(self):
        class ActiveSignature(str):
            def __len__(self):
                raise AssertionError("active signature length must not run")

        class ActiveValues(list):
            def __len__(self):
                raise AssertionError("active signature list length must not run")

            def __getitem__(self, index):
                raise AssertionError("active signature list indexing must not run")

        candidate = event()
        candidate["headers"]["X-Twilio-Signature"] = ActiveSignature(SIGNATURE)
        self.assert_rejected_before_validator(candidate)

        candidate = event()
        del candidate["headers"]["X-Twilio-Signature"]
        candidate["multiValueHeaders"] = {
            "X-Twilio-Signature": ActiveValues([SIGNATURE]),
        }
        self.assert_rejected_before_validator(candidate)

    def test_duplicate_conflicting_and_v2_multivalue_signatures_fail(self):
        candidate = event()
        candidate["headers"]["x-twilio-signature"] = SIGNATURE
        self.assert_rejected_before_validator(candidate)
        for value in ([], SIGNATURE, [SIGNATURE, SIGNATURE], ["B" * 27 + "="]):
            candidate = event()
            candidate["multiValueHeaders"] = {"X-Twilio-Signature": value}
            self.assert_rejected_before_validator(candidate)
        candidate = event("2.0")
        candidate["multiValueHeaders"] = {"X-Twilio-Signature": [SIGNATURE]}
        self.assert_rejected_before_validator(candidate)

    def test_multivalue_signature_growth_cannot_bypass_single_value_check(self):
        candidate = event()
        del candidate["headers"]["X-Twilio-Signature"]
        values = [SIGNATURE]
        candidate["multiValueHeaders"] = {"X-Twilio-Signature": values}

        def grow_before_value_snapshot(items, limit):
            if items is values:
                values.append(SIGNATURE)
            return real_islice(items, limit)

        validator = Mock(return_value=True)
        with patch("zentomic.authentication.islice", grow_before_value_snapshot), \
                self.assertRaisesRegex(
                    ValueError,
                    "^webhook signature must have exactly one value$",
                ):
            validate_form_event(candidate, public_url=URL, validator=validator)
        validator.assert_not_called()

    def test_signature_rescan_keeps_proxy_version_with_header_snapshot(self):
        candidate = event()
        del candidate["headers"]["X-Twilio-Signature"]
        candidate["multiValueHeaders"] = {"X-Twilio-Signature": [SIGNATURE]}

        def mutate_version_during_header_scan(items, limit):
            candidate["version"] = "2.0"
            return real_islice(items, limit)

        validator = Mock(return_value=True)
        with patch(
            "zentomic.authentication.islice",
            mutate_version_during_header_scan,
        ):
            fields = validate_form_event(
                candidate, public_url=URL, validator=validator,
            )
        self.assertEqual(fields["Digits"], "1")
        validator.assert_called_once_with(
            URL,
            {"Digits": "1", "Unknown": " value ", "Empty": "", "Unicode": "é"},
            SIGNATURE,
        )
        self.assertEqual(candidate["version"], "2.0")

    def test_multivalue_signature_snapshot_failure_is_normalized(self):
        candidate = event()
        del candidate["headers"]["X-Twilio-Signature"]
        values = [SIGNATURE]
        candidate["multiValueHeaders"] = {"X-Twilio-Signature": values}

        def fail_value_snapshot(items, limit):
            if items is values:
                raise RuntimeError("synthetic-private-marker")
            return real_islice(items, limit)

        validator = Mock(return_value=True)
        with patch("zentomic.authentication.islice", fail_value_snapshot), \
                self.assertRaisesRegex(
                    ValueError,
                    "^webhook signature values could not be read$",
                ) as caught:
            validate_form_event(candidate, public_url=URL, validator=validator)
        validator.assert_not_called()
        self.assertNotIn("synthetic-private-marker", str(caught.exception))

    def assert_rejected_before_validator(self, candidate, public_url=URL):
        validator = Mock(return_value=True)
        with self.assertRaises(ValueError):
            validate_form_event(candidate, public_url=public_url, validator=validator)
        validator.assert_not_called()

    def test_transport_rejected_before_signature_validation(self):
        for overrides in ({"httpMethod": "GET"}, {"body": "Digits=1&Digits=2"},
                          {"headers": []}, {"multiValueHeaders": []}, {"body": None}):
            self.assert_rejected_before_validator({**event(), **overrides})

    def test_only_explicit_true_is_accepted(self):
        for result in (False, None, 1, "true", {"valid": True}):
            with self.subTest(result=result), self.assertRaises(ValueError):
                validate_form_event(event(), public_url=URL, validator=Mock(return_value=result))

    def test_configuration_validation(self):
        for url in (None, [], "", "/voice", "http://example.invalid/voice",
                    "https:///voice", "https://user:pass@example.invalid/voice",
                    URL + "#fragment", URL + "#", "https://example.invalid:bad/voice",
                    "https://example.invalid:99999/voice", "https://[invalid/voice",
                    " https://example.invalid/voice", URL + "\n", URL + "\x00"):
            with self.subTest(url=url):
                self.assert_rejected_before_validator(event(), public_url=url)
        with self.assertRaises(ValueError):
            validate_form_event(event(), public_url=URL, validator=None)

    def test_request_host_headers_do_not_select_validation_url(self):
        candidate = event()
        candidate["headers"].update({"Host": "untrusted.invalid", "X-Forwarded-Proto": "http"})
        validator = Mock(return_value=True)
        validate_form_event(candidate, public_url=URL, validator=validator)
        self.assertEqual(validator.call_args.args[0], URL)

    def test_non_utf8_callback_urls_are_rejected_before_validator(self):
        for character in ("\ud800", "\udfff"):
            for url in (f"https://exam{character}ple.invalid/voice",
                        f"https://example.invalid/{character}",
                        f"https://example.invalid/voice?value={character}"):
                with self.subTest(character=ascii(character), url=ascii(url)):
                    validator = Mock(return_value=True)
                    with self.assertRaises(ValueError) as caught:
                        validate_form_event(event(), public_url=url, validator=validator)
                    validator.assert_not_called()
                    self.assertEqual(str(caught.exception),
                                     "public_url must be a configured HTTPS callback URL")

    def test_invisible_unicode_controls_in_callback_urls_are_rejected(self):
        for character in ("\u200b", "\u202e", "\ufeff"):
            for url in (f"https://exam{character}ple.invalid/voice",
                        f"https://example.invalid/{character}voice",
                        f"https://example.invalid/voice?value={character}"):
                with self.subTest(character=ascii(character), url=ascii(url)):
                    validator = Mock(return_value=True)
                    with patch("zentomic.authentication.parse_form_event") as parse:
                        with self.assertRaisesRegex(
                            ValueError,
                            "^public_url must be a configured HTTPS callback URL$",
                        ):
                            validate_form_event(
                                event(), public_url=url, validator=validator,
                            )
                    parse.assert_not_called()
                    validator.assert_not_called()

    def test_unicode_noncharacters_in_callback_urls_are_rejected(self):
        for character in (
            "\ufdd0", "\ufdef", "\ufffe", "\uffff",
            "\U0001fffe", "\U0010ffff",
        ):
            for url in (
                f"https://exam{character}ple.invalid/voice",
                f"https://example.invalid/{character}voice",
                f"https://example.invalid/voice?value={character}",
            ):
                with self.subTest(character=ascii(character), url=ascii(url)):
                    validator = Mock(return_value=True)
                    with patch("zentomic.authentication.parse_form_event") as parse:
                        with self.assertRaisesRegex(
                            ValueError,
                            "^public_url must be a configured HTTPS callback URL$",
                        ):
                            validate_form_event(
                                event(), public_url=url, validator=validator,
                            )
                    parse.assert_not_called()
                    validator.assert_not_called()

    def test_valid_unicode_callback_urls_reach_validator_unchanged(self):
        for url in ("https://example.invalid/café?value=\U0001f600",
                    "https://example.invalid/caf%C3%A9?value=%F0%9F%98%80"):
            with self.subTest(url=url):
                validator = Mock(return_value=True)
                validate_form_event(event(), public_url=url, validator=validator)
                self.assertEqual(validator.call_args.args[0], url)

    def test_callback_url_byte_limit(self):
        prefix = "https://example.invalid/"
        exact_ascii = prefix + "a" * (MAX_PUBLIC_URL_BYTES - len(prefix))
        remaining = MAX_PUBLIC_URL_BYTES - len(prefix)
        exact_unicode = prefix + "é" * (remaining // 2) + "a" * (remaining % 2)
        for url in (exact_ascii, exact_unicode):
            with self.subTest(kind="boundary", size=len(url.encode("utf-8"))):
                validator = Mock(return_value=True)
                validate_form_event(event(), public_url=url, validator=validator)
                validator.assert_called_once()
                self.assertEqual(validator.call_args.args[0], url)
                self.assertEqual(validator.call_args.args[2], SIGNATURE)

        for url in (exact_ascii + "a", exact_unicode + "é"):
            with self.subTest(kind="oversized", size=len(url.encode("utf-8"))):
                self.assert_rejected_before_validator(event(), public_url=url)

    def test_clearly_oversized_callback_url_fails_before_content_work(self):
        class OversizedUrl(str):
            def __iter__(self):
                raise AssertionError("oversized URL must not be scanned")

            def encode(self, *args, **kwargs):
                raise AssertionError("oversized URL must not be encoded")

        url = OversizedUrl("x" * (MAX_PUBLIC_URL_BYTES + 1))
        with patch("zentomic.authentication.parse_form_event") as parse:
            self.assert_rejected_before_validator(event(), public_url=url)
        parse.assert_not_called()

    def test_callback_url_subclass_is_rejected_without_running_overrides(self):
        class HostileUrl(str):
            def __len__(self):
                raise RuntimeError("synthetic-private-marker")

            def encode(self, *args, **kwargs):
                raise RuntimeError("synthetic-private-marker")

        validator = Mock(return_value=True)
        with patch("zentomic.authentication.parse_form_event") as parse, \
                self.assertRaisesRegex(
                    ValueError,
                    "^public_url must be a configured HTTPS callback URL$",
                ) as caught:
            validate_form_event(
                event(), public_url=HostileUrl(URL), validator=validator,
            )
        parse.assert_not_called()
        validator.assert_not_called()
        self.assertNotIn("synthetic-private-marker", str(caught.exception))

    def test_malformed_callback_url_escapes_fail_before_transport_or_validator(self):
        for escape in ("%", "%2", "%GG", "%2G", "%G2", "%２Ｆ"):
            for url in (f"https://example.invalid/voice/{escape}",
                        f"https://example.invalid/voice?value={escape}"):
                with self.subTest(url=url):
                    validator = Mock(return_value=True)
                    with patch("zentomic.authentication.parse_form_event") as parse:
                        with self.assertRaisesRegex(
                            ValueError, "^public_url must be a configured HTTPS callback URL$",
                        ):
                            validate_form_event(event(), public_url=url, validator=validator)
                    parse.assert_not_called()
                    validator.assert_not_called()

    def test_valid_callback_url_escapes_are_not_decoded_or_normalized(self):
        for suffix in ("/path%2fpart", "/path%2Fpart", "/literal%25",
                       "/literal%252G", "/voice?x=%26%3D&x=%2b&blank="):
            url = "https://example.invalid" + suffix
            with self.subTest(url=url):
                validator = Mock(return_value=True)
                validate_form_event(event(), public_url=url, validator=validator)
                self.assertEqual(validator.call_args.args[0], url)

    def test_validator_cannot_mutate_returned_fields_or_event(self):
        candidate = event()
        original = copy.deepcopy(candidate)

        def validator(url, fields, signature):
            fields["Digits"] = "9"
            return True

        self.assertEqual(validate_form_event(candidate, public_url=URL, validator=validator)["Digits"], "1")
        self.assertEqual(candidate, original)

    def test_validator_failure_is_private_and_offline(self):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output), patch.dict("os.environ", {}, clear=True), \
                patch("socket.socket", side_effect=AssertionError("Network forbidden")):
            with self.assertRaises(ValueError) as caught:
                validate_form_event(event(), public_url=URL,
                                    validator=Mock(side_effect=RuntimeError("synthetic-private-marker")))
            validate_form_event(event(), public_url=URL, validator=Mock(return_value=True))
        self.assertEqual(str(caught.exception), "webhook signature validation failed")
        self.assertTrue(caught.exception.__suppress_context__)
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
