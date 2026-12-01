"""Offline IVR routing tests with synthetic, opaque target identifiers."""

from collections.abc import Mapping
import copy
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from itertools import islice as real_islice
from types import MappingProxyType
from unittest.mock import patch

from zentomic.routing import MAX_DTMF_ROUTES, resolve_dtmf


class OversizedMenu(Mapping):
    """Expose an invalid menu whose values must never be copied."""

    def __iter__(self):
        return iter(str(index) for index in range(MAX_DTMF_ROUTES + 1))

    def __len__(self):
        return MAX_DTMF_ROUTES + 1

    def __getitem__(self, key):
        raise AssertionError("oversized menu values must not be read")


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.routes = {"0": "reception", "1": "sales", "2": "support"}

    def resolve(self, digits, routes=None):
        return resolve_dtmf(
            digits, self.routes if routes is None else routes,
            fallback_target="reception",
        )

    def test_routes_each_configured_symbol(self):
        for digit, target in self.routes.items():
            with self.subTest(digit=digit):
                self.assertEqual(self.resolve(digit), target)

    def test_supports_all_twelve_dtmf_symbols(self):
        routes = {
            symbol: f"team-{index}"
            for index, symbol in enumerate("0123456789*#")
        }
        for digit, target in routes.items():
            with self.subTest(digit=digit):
                self.assertEqual(self.resolve(digit, routes), target)

    def test_rejects_more_than_twelve_routes_before_copying_values(self):
        with self.assertRaisesRegex(ValueError, "^routes must contain at most 12 entries$"):
            self.resolve("1", OversizedMenu())

    def test_plain_dictionary_snapshot_keeps_key_value_pairs_together(self):
        routes = {"1": "sales"}

        def mutate_after_iteration(items, limit):
            snapshot = real_islice(items, limit)

            class MutatingIterator:
                def __iter__(self):
                    return self

                def __next__(self):
                    try:
                        return next(snapshot)
                    except StopIteration:
                        routes["1"] = "support"
                        raise

            return MutatingIterator()

        with patch("zentomic.routing.islice", mutate_after_iteration):
            self.assertEqual(self.resolve("1", routes), "sales")
        self.assertEqual(routes, {"1": "support"})

    def test_unmapped_digit_and_empty_menu_use_fallback(self):
        self.assertEqual(self.resolve("9"), "reception")
        self.assertEqual(self.resolve("1", {}), "reception")

    def test_missing_or_malformed_input_uses_fallback(self):
        for digits in (None, "", "12", " 1", "1 ", "1\n", "x", "１", "١", 1, True, [], {}):
            with self.subTest(digits=digits):
                self.assertEqual(self.resolve(digits), "reception")

    def test_active_digit_subclass_falls_back_without_running_overrides(self):
        class ActiveDigits(str):
            def __len__(self):
                raise AssertionError("active digits length must not run")

            def __hash__(self):
                raise AssertionError("active digits hash must not run")

            def __eq__(self, other):
                raise AssertionError("active digits comparison must not run")

        self.assertEqual(self.resolve(ActiveDigits("1")), "reception")

    def test_nonmapping_configuration_is_rejected(self):
        for routes in (None, [], "invalid", 1):
            with self.subTest(routes=routes), self.assertRaises(ValueError):
                resolve_dtmf("1", routes, fallback_target="reception")

    def test_invalid_keys_are_rejected_even_for_missing_input(self):
        for digit in (None, 1, True, "", "12", " 1", "x", "１", "١"):
            with self.subTest(digit=digit), self.assertRaises(ValueError):
                self.resolve(None, {digit: "sales"})

    def test_active_route_key_subclass_is_rejected_without_running_length(self):
        class ActiveKey(str):
            def __len__(self):
                raise AssertionError("active route-key length must not run")

        with self.assertRaisesRegex(ValueError, "^route keys must be single DTMF symbols$"):
            self.resolve(None, {ActiveKey("1"): "sales"})

    def test_active_route_key_is_rejected_before_value_lookup(self):
        class ActiveKey(str):
            touched = False

            def _activate(self, *args, **kwargs):
                self.touched = True
                raise AssertionError("active route-key override executed")

            __hash__ = _activate
            __eq__ = _activate
            __len__ = _activate

        key = ActiveKey("1")

        class ActiveKeyMapping(Mapping):
            def __iter__(self):
                yield key

            def __len__(self):
                return 1

            def __getitem__(self, item):
                raise AssertionError("invalid route key must not read a value")

        with self.assertRaisesRegex(
            ValueError, "^route keys must be single DTMF symbols$",
        ):
            self.resolve(None, ActiveKeyMapping())
        self.assertFalse(key.touched)

    def test_duplicate_route_keys_are_rejected_before_value_lookup(self):
        class DuplicateKeyMapping(Mapping):
            def __iter__(self):
                yield from ("1", "1")

            def __len__(self):
                return 2

            def __getitem__(self, key):
                raise AssertionError("ambiguous routes must not read values")

        with self.assertRaisesRegex(
            ValueError, "^route keys must be unique DTMF symbols$",
        ):
            self.resolve(None, DuplicateKeyMapping())

    def test_failing_route_adapter_is_normalized_privately(self):
        class FailingRoutes(Mapping):
            def __iter__(self):
                raise RuntimeError("synthetic-private-marker")

            def __len__(self):
                return 1

            def __getitem__(self, key):
                raise RuntimeError("synthetic-private-marker")

        with self.assertRaisesRegex(
            ValueError, "^routes could not be read$",
        ) as caught:
            self.resolve(None, FailingRoutes())
        self.assertNotIn("synthetic-private-marker", str(caught.exception))

    def test_failing_route_value_lookup_is_normalized_privately(self):
        class FailingRoutes(Mapping):
            def __iter__(self):
                yield "1"

            def __len__(self):
                return 1

            def __getitem__(self, key):
                raise RuntimeError("synthetic-private-marker")

        with self.assertRaisesRegex(
            ValueError, "^route values could not be read$",
        ) as caught:
            self.resolve(None, FailingRoutes())
        self.assertNotIn("synthetic-private-marker", str(caught.exception))

    def test_invalid_targets_are_rejected_even_on_unused_routes(self):
        for target in (None, "", " \t\n", 1, [], {}):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.resolve("0", {"0": "reception", "1": target})

    def test_fallback_must_be_nonblank_string(self):
        for target in (None, "", " \t\n", 1, [], {}):
            with self.subTest(target=target), self.assertRaises(ValueError):
                resolve_dtmf("1", self.routes, fallback_target=target)

    def test_accepts_readonly_mapping_without_mutating_it(self):
        original = copy.deepcopy(self.routes)
        self.assertEqual(self.resolve("1", MappingProxyType(self.routes)), "sales")
        self.assertEqual(self.routes, original)

    def test_target_identifiers_are_preserved(self):
        self.assertEqual(self.resolve("1", {"1": "team/Sales"}), "team/Sales")
        self.assertEqual(resolve_dtmf(None, {}, fallback_target="team/Reception"), "team/Reception")

    def test_target_identifiers_reject_invisible_controls(self):
        for character in ("\x00", "\n", "\u200b", "\u202e", "\u2028", "\ufeff"):
            with self.subTest(character=ascii(character)):
                with self.assertRaisesRegex(ValueError, "^route targets must be nonblank"):
                    self.resolve("1", {"1": f"team{character}sales"})
                with self.assertRaisesRegex(ValueError, "^fallback_target must be a nonblank"):
                    resolve_dtmf(
                        "1", self.routes,
                        fallback_target=f"team{character}reception",
                    )

    def test_target_identifiers_reject_unicode_noncharacters(self):
        for character in (
            "\ufdd0", "\ufdef", "\ufffe", "\uffff",
            "\U0001fffe", "\U0010ffff",
        ):
            with self.subTest(character=ascii(character)):
                with self.assertRaisesRegex(ValueError, "^route targets must be nonblank"):
                    self.resolve("1", {"1": f"team{character}sales"})
                with self.assertRaisesRegex(ValueError, "^fallback_target must be a nonblank"):
                    resolve_dtmf(
                        "1", self.routes,
                        fallback_target=f"team{character}reception",
                    )

    def test_visible_unicode_target_identifiers_are_preserved(self):
        routes = {"1": "équipe/ventes-\U0001f600"}
        self.assertEqual(self.resolve("1", routes), "équipe/ventes-\U0001f600")

    def test_requires_no_network_environment_or_logging(self):
        output = StringIO()
        with patch.dict("os.environ", {}, clear=True), patch(
            "socket.socket", side_effect=AssertionError("Network forbidden")
        ), redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(self.resolve("2"), "support")
        self.assertEqual(output.getvalue(), "")

    def test_configuration_errors_do_not_expose_target_contents(self):
        with self.assertRaises(ValueError) as error:
            self.resolve("1", {"invalid": "synthetic-private-marker"})
        self.assertNotIn("synthetic-private-marker", str(error.exception))


if __name__ == "__main__":
    unittest.main()
