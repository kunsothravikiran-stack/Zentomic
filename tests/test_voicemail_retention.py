"""Bounded voicemail tombstone cleanup using synthetic identifiers only."""

import json
import unittest
from collections.abc import Mapping
from itertools import islice as real_islice
from unittest.mock import Mock, patch

from zentomic.voicemail_retention import (
    purge_due_voicemail_recording_status_expiry_batch,
    purge_due_voicemail_recording_status_expiry_batch_report,
    VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES,
    VOICEMAIL_EXPIRY_PURGE_TELEMETRY_SCHEMA_VERSION,
    VoicemailExpiryPurgeBatchCounts,
    VoicemailExpiryPurgeBatchReport,
)
from zentomic.voicemail_status import VoicemailRecordingStatus
from zentomic.voicemail_status_store import (
    DueVoicemailExpiry,
    InMemoryVoicemailStatusStore,
    list_due_voicemail_recording_status_expiries,
    VoicemailRecordingStatusSnapshot,
    VoicemailStatusConflictError,
)


class PurgeDueVoicemailExpiryBatchTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryVoicemailStatusStore()

    def add_expiry(self, call_sid, recording_byte, deadline):
        recording_sid = "RE" + recording_byte * 32
        status = VoicemailRecordingStatus("available", recording_sid, 12)
        self.store.record("workspace", call_sid, status)
        snapshot = self.store.expire_and_inspect(
            "workspace", call_sid, recording_sid,
            expected_status=status, purge_after_ms=deadline,
        )
        return DueVoicemailExpiry(call_sid, recording_sid, snapshot)

    def list_due(self):
        return list_due_voicemail_recording_status_expiries(
            "workspace", now_ms=10_000, store=self.store,
        )

    def purge_batch(self, **overrides):
        config = {
            "workspace_id": "workspace",
            "now_ms": 10_000,
            "limit": 100,
            "store": self.store,
        }
        config.update(overrides)
        return purge_due_voicemail_recording_status_expiry_batch(**config)

    def purge_batch_report(self, **overrides):
        config = {
            "workspace_id": "workspace",
            "now_ms": 10_000,
            "limit": 100,
            "store": self.store,
        }
        config.update(overrides)
        return purge_due_voicemail_recording_status_expiry_batch_report(
            **config
        )

    def test_purges_a_bounded_batch_in_discovery_order(self):
        last = self.add_expiry("call-b", "b", 9_000)
        first = self.add_expiry("call-b", "a", 8_000)
        second = self.add_expiry("call-a", "c", 9_000)

        self.assertEqual(self.purge_batch(limit=2), (first, second))
        self.assertEqual(self.list_due(), (last,))
        for candidate in (first, second):
            self.assertEqual(
                self.store.inspect(
                    "workspace", candidate.call_sid, candidate.recording_sid,
                ),
                VoicemailRecordingStatusSnapshot(),
            )

    def test_stale_candidate_does_not_block_the_rest_of_the_batch(self):
        stale = self.add_expiry("call-a", "a", 8_000)
        current = self.add_expiry("call-b", "b", 9_000)

        class HoldFirstCandidateStore:
            def __init__(self, wrapped):
                self.wrapped = wrapped

            def list_due_expiries(self, workspace_id, *, now_ms, limit):
                candidates = self.wrapped.list_due_expiries(
                    workspace_id, now_ms=now_ms, limit=limit,
                )
                candidate = candidates[0]
                self.wrapped.unschedule_expiry_deadline(
                    workspace_id,
                    candidate.call_sid,
                    candidate.recording_sid,
                    expected_version=candidate.snapshot.expiry_version,
                    expected_purge_after_ms=candidate.snapshot.purge_after_ms,
                )
                return candidates

            def purge_expired_if_due(self, *args, **kwargs):
                return self.wrapped.purge_expired_if_due(*args, **kwargs)

        store = HoldFirstCandidateStore(self.store)
        self.assertEqual(self.purge_batch(store=store), (current,))
        self.assertEqual(
            self.store.inspect(
                "workspace", stale.call_sid, stale.recording_sid,
            ),
            VoicemailRecordingStatusSnapshot(
                expired=True,
                expiry_version=stale.snapshot.expiry_version,
            ),
        )

    def test_candidate_without_receipt_is_skipped(self):
        candidate = self.add_expiry("call", "a", 8_000)
        store = Mock()
        store.list_due_expiries.return_value = (candidate,)
        store.purge_expired_if_due.return_value = None

        report = self.purge_batch_report(store=store)

        self.assertEqual(report.purged, ())
        self.assertEqual(report.no_receipt, (candidate,))
        self.assertEqual(report.missing, report.no_receipt)
        self.assertEqual(report.unconfirmed, (candidate,))
        self.assertEqual(report.counts.no_receipt, 1)
        self.assertEqual(report.counts.missing, report.counts.no_receipt)
        self.assertEqual(report.counts.unconfirmed, 1)
        store.purge_expired_if_due.assert_called_once()

    def test_report_classifies_each_candidate_in_discovery_order(self):
        purged = self.add_expiry("call-a", "a", 8_000)
        missing = self.add_expiry("call-b", "b", 9_000)
        conflicted = self.add_expiry("call-c", "c", 9_500)
        store = Mock()
        store.list_due_expiries.return_value = (
            purged, missing, conflicted,
        )
        store.purge_expired_if_due.side_effect = (
            purged.snapshot,
            None,
            VoicemailStatusConflictError("synthetic contention"),
        )

        report = self.purge_batch_report(store=store)

        self.assertEqual(
            report,
            VoicemailExpiryPurgeBatchReport(
                discovered=(purged, missing, conflicted),
                purged=(purged,),
                conflicted=(conflicted,),
                missing=(missing,),
            ),
        )
        self.assertEqual(store.purge_expired_if_due.call_count, 3)
        self.assertEqual(report.unconfirmed, (missing, conflicted))
        self.assertEqual(report.counts.unconfirmed, 2)

    def test_report_exposes_scalar_counts_and_discovery_saturation(self):
        purged = self.add_expiry("call-a", "a", 8_000)
        conflicted = self.add_expiry("call-b", "b", 9_000)
        store = Mock()
        store.list_due_expiries.return_value = (purged, conflicted)
        store.purge_expired_if_due.side_effect = (
            purged.snapshot,
            VoicemailStatusConflictError("synthetic contention"),
        )

        report = self.purge_batch_report(store=store, limit=2)

        self.assertEqual(report.limit, 2)
        self.assertEqual(
            report.counts,
            VoicemailExpiryPurgeBatchCounts(
                discovered=2,
                purged=1,
                conflicted=1,
                missing=0,
                discovery_limit_reached=True,
            ),
        )

    def test_counts_reject_incomplete_or_malformed_telemetry(self):
        invalid = (
            {"discovered": 1, "purged": 0, "conflicted": 0, "missing": 0,
             "discovery_limit_reached": False},
            {"discovered": True, "purged": 1, "conflicted": 0, "missing": 0,
             "discovery_limit_reached": False},
            {"discovered": 0, "purged": 0, "conflicted": 0, "missing": 0,
             "discovery_limit_reached": 0},
            {"discovered": 0, "purged": 0, "conflicted": 0, "missing": 0,
             "discovery_limit_reached": True},
        )
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                VoicemailExpiryPurgeBatchCounts(**values)

    def test_counts_classify_follow_up_for_saturation_or_unconfirmed_work(self):
        cases = (
            ({"discovered": 1, "purged": 1, "conflicted": 0, "missing": 0,
              "discovery_limit_reached": True},
             ("discovery_limit_reached",), "drain"),
            ({"discovered": 1, "purged": 0, "conflicted": 1, "missing": 0,
              "discovery_limit_reached": False}, ("conflicted",), "retry"),
            ({"discovered": 1, "purged": 0, "conflicted": 0, "missing": 1,
              "discovery_limit_reached": False}, ("no_receipt",), "retry"),
            ({"discovered": 3, "purged": 0, "conflicted": 2, "missing": 1,
              "discovery_limit_reached": True},
             ("discovery_limit_reached", "conflicted", "no_receipt"),
             "retry"),
            ({"discovered": 1, "purged": 1, "conflicted": 0,
              "missing": 0, "discovery_limit_reached": False}, (), "none"),
            ({"discovered": 0, "purged": 0, "conflicted": 0, "missing": 0,
              "discovery_limit_reached": False}, (), "none"),
        )
        for values, expected_reasons, expected_action in cases:
            with self.subTest(values=values):
                counts = VoicemailExpiryPurgeBatchCounts(**values)
                self.assertEqual(counts.follow_up_reasons, expected_reasons)
                self.assertEqual(counts.follow_up_action, expected_action)
                self.assertIs(
                    counts.follow_up_recommended, bool(expected_reasons)
                )

    def test_report_exposes_follow_up_scheduling_hint(self):
        candidate = self.add_expiry("call", "a", 8_000)
        store = Mock()
        store.list_due_expiries.return_value = (candidate,)
        store.purge_expired_if_due.return_value = None

        report = self.purge_batch_report(store=store)

        self.assertTrue(report.follow_up_recommended)
        self.assertEqual(
            report.follow_up_recommended,
            report.counts.follow_up_recommended,
        )
        self.assertEqual(report.follow_up_reasons, ("no_receipt",))
        self.assertEqual(
            report.follow_up_reasons,
            report.counts.follow_up_reasons,
        )
        self.assertEqual(report.follow_up_action, "retry")
        self.assertEqual(report.follow_up_action, report.counts.follow_up_action)

    def test_report_exposes_canonical_json_telemetry(self):
        purged = self.add_expiry("call-a", "a", 8_000)
        conflicted = self.add_expiry("call-b", "b", 9_000)
        store = Mock()
        store.list_due_expiries.return_value = (purged, conflicted)
        store.purge_expired_if_due.side_effect = (
            purged.snapshot,
            VoicemailStatusConflictError("synthetic contention"),
        )

        report = self.purge_batch_report(store=store, limit=2)
        expected = {
            "schema_version": 1,
            "discovered": 2,
            "purged": 1,
            "conflicted": 1,
            "no_receipt": 0,
            "unconfirmed": 1,
            "discovery_limit_reached": True,
            "follow_up_recommended": True,
            "follow_up_action": "retry",
            "follow_up_reasons": ("discovery_limit_reached", "conflicted"),
        }

        telemetry = report.as_telemetry()
        self.assertEqual(telemetry, expected)
        self.assertEqual(telemetry, report.counts.as_telemetry())
        self.assertEqual(
            telemetry["schema_version"],
            VOICEMAIL_EXPIRY_PURGE_TELEMETRY_SCHEMA_VERSION,
        )
        self.assertNotIn("missing", telemetry)
        self.assertEqual(json.loads(json.dumps(telemetry))["no_receipt"], 0)
        telemetry["purged"] = 99
        self.assertEqual(report.as_telemetry(), expected)

        payload = report.to_telemetry_json()
        self.assertNotIn(" ", payload)
        self.assertEqual(payload, report.counts.to_telemetry_json())
        self.assertEqual(
            report.to_telemetry_json_bytes(), payload.encode("utf-8"),
        )
        self.assertEqual(
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload),
            report.counts,
        )

    def test_counts_export_deterministic_compact_json_telemetry(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=3,
            purged=1,
            conflicted=1,
            missing=1,
            discovery_limit_reached=True,
        )

        payload = counts.to_telemetry_json()

        self.assertEqual(payload, counts.to_telemetry_json())
        self.assertEqual(payload, json.dumps(
            counts.as_telemetry(),
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ))
        byte_payload = counts.to_telemetry_json_bytes()
        self.assertIs(type(byte_payload), bytes)
        self.assertEqual(byte_payload, payload.encode("utf-8"))
        self.assertEqual(
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload),
            counts,
        )
        self.assertEqual(
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json(byte_payload),
            counts,
        )

    def test_counts_refuse_to_emit_oversized_json_telemetry(self):
        oversized_count = 10 ** 2_000
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=oversized_count,
            purged=oversized_count,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        )

        for producer in (
            counts.to_telemetry_json,
            counts.to_telemetry_json_bytes,
        ):
            with self.subTest(producer=producer.__name__), self.assertRaisesRegex(
                ValueError,
                f"{VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES} UTF-8 bytes",
            ):
                producer()

    def test_counts_reject_extreme_integer_before_json_conversion(self):
        oversized_count = 10 ** (
            VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES + 500
        )
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=oversized_count,
            purged=oversized_count,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        )

        for producer in (
            counts.to_telemetry_json,
            counts.to_telemetry_json_bytes,
        ):
            with self.subTest(producer=producer.__name__), self.assertRaisesRegex(
                ValueError,
                f"{VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES} UTF-8 bytes",
            ):
                producer()

    def test_counts_restore_direct_and_json_round_tripped_telemetry(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=3,
            purged=1,
            conflicted=1,
            missing=1,
            discovery_limit_reached=True,
        )
        direct = counts.as_telemetry()
        round_tripped = json.loads(json.dumps(direct))

        self.assertEqual(
            VoicemailExpiryPurgeBatchCounts.from_telemetry(direct), counts,
        )
        self.assertEqual(
            VoicemailExpiryPurgeBatchCounts.from_telemetry(round_tripped),
            counts,
        )

    def test_counts_bound_direct_telemetry_field_iteration(self):
        valid = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()

        class OversizedTelemetry(Mapping):
            def __getitem__(self, key):
                raise AssertionError("oversized mapping values must not be read")

            def __iter__(self):
                yield from valid
                yield "extra"
                raise AssertionError("field validation must stop after one extra key")

            def __len__(self):
                return len(valid)

        with self.assertRaisesRegex(
            ValueError,
            "^telemetry fields must exactly match schema version 1$",
        ):
            VoicemailExpiryPurgeBatchCounts.from_telemetry(
                OversizedTelemetry()
            )

    def test_counts_snapshot_plain_telemetry_pairs_together(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        )
        telemetry = counts.as_telemetry()

        def mutate_after_snapshot(items, limit):
            snapshot = tuple(real_islice(items, limit))
            telemetry["discovered"] = 1
            telemetry["unconfirmed"] = 1
            telemetry["follow_up_recommended"] = True
            telemetry["follow_up_action"] = "retry"
            telemetry["follow_up_reasons"] = ("no_receipt",)
            return iter(snapshot)

        with patch(
            "zentomic.voicemail_retention.islice", mutate_after_snapshot,
        ):
            self.assertEqual(
                VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry),
                counts,
            )

    def test_counts_reject_plain_telemetry_growth_during_snapshot(self):
        telemetry = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()

        def grow_before_snapshot(items, limit):
            telemetry["extra"] = None
            return real_islice(items, limit)

        with patch(
            "zentomic.voicemail_retention.islice", grow_before_snapshot,
        ), self.assertRaisesRegex(
            ValueError,
            "^telemetry fields must exactly match schema version 1$",
        ):
            VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry)

    def test_counts_normalize_plain_telemetry_snapshot_failure(self):
        telemetry = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()

        with patch(
            "zentomic.voicemail_retention.islice",
            side_effect=RuntimeError("customer-secret-reference"),
        ), self.assertRaisesRegex(
            ValueError, "^telemetry mapping is unavailable$",
        ) as raised:
            VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry)
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)

    def test_counts_bound_direct_telemetry_field_name_hashing(self):
        valid = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()
        fields = list(valid)
        fields[-1] = "x" * 4_096

        class OversizedFieldTelemetry(Mapping):
            def __getitem__(self, key):
                raise AssertionError("invalid mapping values must not be read")

            def __iter__(self):
                return iter(fields)

            def __len__(self):
                return len(fields)

        with patch(
            "zentomic.voicemail_retention.set",
            side_effect=AssertionError("oversized names must not be hashed"),
            create=True,
        ), self.assertRaisesRegex(
            ValueError,
            "^telemetry fields must exactly match schema version 1$",
        ):
            VoicemailExpiryPurgeBatchCounts.from_telemetry(
                OversizedFieldTelemetry()
            )

    def test_counts_normalize_unavailable_direct_telemetry_mappings(self):
        valid = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()

        class UnreadableFields(Mapping):
            def __getitem__(self, key):
                return valid[key]

            def __iter__(self):
                raise RuntimeError("customer-secret-reference")

            def __len__(self):
                return len(valid)

        class UnreadableValues(Mapping):
            def __getitem__(self, key):
                raise RuntimeError("customer-secret-reference")

            def __iter__(self):
                return iter(valid)

            def __len__(self):
                return len(valid)

        for telemetry in (UnreadableFields(), UnreadableValues()):
            with self.subTest(mapping_type=type(telemetry).__name__):
                with self.assertRaisesRegex(
                    ValueError, "^telemetry mapping is unavailable$",
                ) as raised:
                    VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry)
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)
                self.assertNotIn(
                    "customer-secret-reference", str(raised.exception),
                )

    def test_counts_bound_direct_telemetry_follow_up_reasons(self):
        telemetry = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()
        telemetry["follow_up_reasons"] = ["extra"]

        with patch(
            "zentomic.voicemail_retention.any",
            side_effect=(
                False,
                AssertionError("oversized reasons must not be scanned"),
            ),
            create=True,
        ), self.assertRaisesRegex(
            ValueError,
            "^telemetry follow_up_reasons does not match scalar outcomes$",
        ):
            VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry)

    def test_counts_snapshot_direct_telemetry_follow_up_reasons(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=1,
            purged=0,
            conflicted=0,
            missing=1,
            discovery_limit_reached=False,
        )
        telemetry = counts.as_telemetry()
        reasons = list(telemetry["follow_up_reasons"])
        telemetry["follow_up_reasons"] = reasons

        def mutate_after_reason_snapshot(items, limit):
            snapshot = real_islice(items, limit)
            if items is not reasons:
                return snapshot

            class MutatingIterator:
                def __iter__(self):
                    return self

                def __next__(self):
                    try:
                        return next(snapshot)
                    except StopIteration:
                        reasons[:] = ["conflicted"]
                        raise

            return MutatingIterator()

        with patch(
            "zentomic.voicemail_retention.islice",
            mutate_after_reason_snapshot,
        ):
            self.assertEqual(
                VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry),
                counts,
            )
        self.assertEqual(reasons, ["conflicted"])

    def test_counts_normalize_follow_up_reason_snapshot_failure(self):
        telemetry = VoicemailExpiryPurgeBatchCounts(
            discovered=1,
            purged=0,
            conflicted=0,
            missing=1,
            discovery_limit_reached=False,
        ).as_telemetry()
        reasons = list(telemetry["follow_up_reasons"])
        telemetry["follow_up_reasons"] = reasons

        def fail_reason_snapshot(items, limit):
            if items is reasons:
                raise RuntimeError("customer-secret-reference")
            return real_islice(items, limit)

        with patch(
            "zentomic.voicemail_retention.islice", fail_reason_snapshot,
        ), self.assertRaisesRegex(
            ValueError, "^telemetry follow_up_reasons is unavailable$",
        ) as raised:
            VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry)
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)
        self.assertNotIn("customer-secret-reference", str(raised.exception))

    def test_counts_bound_direct_telemetry_integers_before_arithmetic(self):
        oversized_count = 10 ** (
            VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES + 500
        )
        telemetry = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()
        telemetry["discovered"] = oversized_count
        telemetry["purged"] = oversized_count

        with patch.object(
            VoicemailExpiryPurgeBatchCounts,
            "__post_init__",
            side_effect=AssertionError("oversized counts must not be added"),
        ), self.assertRaisesRegex(
            ValueError, "^telemetry count exceeds the supported size$",
        ):
            VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry)

    def test_counts_restore_strict_json_telemetry(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=3,
            purged=1,
            conflicted=1,
            missing=1,
            discovery_limit_reached=True,
        )
        payload = json.dumps(counts.as_telemetry())

        for encoded in (
            payload,
            payload.encode(),
            bytearray(payload, "utf-8"),
            memoryview(payload.encode()),
        ):
            with self.subTest(payload_type=type(encoded).__name__):
                self.assertEqual(
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(encoded),
                    counts,
                )

    def test_counts_use_actual_byte_buffer_size_and_contents(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        )

        class MisleadingBytes(bytes):
            def __len__(self):
                return 0

            def __bytes__(self):
                raise AssertionError("byte conversion hook must not run")

        class MisleadingBytearray(bytearray):
            def __len__(self):
                return 0

            def __bytes__(self):
                raise AssertionError("byte conversion hook must not run")

        for buffer_type in (MisleadingBytes, MisleadingBytearray):
            with self.subTest(buffer_type=buffer_type.__name__):
                payload = buffer_type(counts.to_telemetry_json_bytes())
                self.assertEqual(
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(
                        payload
                    ),
                    counts,
                )
                oversized = buffer_type(
                    b" " * (
                        VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES + 1
                    )
                )
                with self.assertRaisesRegex(
                    ValueError,
                    f"{VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES} UTF-8 bytes",
                ):
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(
                        oversized
                    )

    def test_counts_use_actual_text_size_and_contents(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        )

        class MisleadingText(str):
            def __len__(self):
                return 0

            def encode(self, *args, **kwargs):
                raise AssertionError("text encoding hook must not run")

            def __str__(self):
                raise AssertionError("text conversion hook must not run")

        payload = MisleadingText(counts.to_telemetry_json())
        self.assertEqual(
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload),
            counts,
        )
        oversized = MisleadingText(
            " " * (VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES + 1)
        )
        with self.assertRaisesRegex(
            ValueError,
            f"{VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES} UTF-8 bytes",
        ):
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json(oversized)

    def test_counts_reject_ambiguous_or_nonstandard_json_telemetry(self):
        valid = json.dumps(
            VoicemailExpiryPurgeBatchCounts(
                discovered=0,
                purged=0,
                conflicted=0,
                missing=0,
                discovery_limit_reached=False,
            ).as_telemetry()
        )
        duplicate = valid.replace(
            '"schema_version": 1',
            '"schema_version": 1, "schema_version": 1',
        )

        for payload, message in (
            (duplicate, "duplicate object field"),
            (valid.replace('"discovered": 0', '"discovered": NaN'),
             "non-standard constant"),
            ("[]", "must be a mapping"),
            (b"\xff", "utf-8"),
            ({}, "text or a byte buffer"),
        ):
            with self.subTest(payload=payload), self.assertRaisesRegex(
                ValueError, message,
            ):
                VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload)

    def test_counts_normalize_malformed_json_errors(self):
        malformed = '{"customer-secret-reference":'

        for payload in (malformed, malformed.encode("utf-8")):
            with self.subTest(payload_type=type(payload).__name__):
                with self.assertRaisesRegex(
                    ValueError, "^telemetry JSON is invalid$",
                ) as raised:
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload)
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)
                self.assertNotIn("customer-secret-reference", str(raised.exception))

    def test_counts_normalize_json_recursion_errors(self):
        payload = '{"customer-secret-reference": true}'

        for encoded in (payload, payload.encode("utf-8")):
            with self.subTest(payload_type=type(encoded).__name__), patch(
                "zentomic.voicemail_retention.json.loads",
                side_effect=RecursionError("customer-secret-reference"),
            ):
                with self.assertRaisesRegex(
                    ValueError, "^telemetry JSON is invalid$",
                ) as raised:
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(encoded)
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)
                self.assertNotIn("customer-secret-reference", str(raised.exception))

    def test_counts_hide_invalid_unicode_decoder_details(self):
        for payload, message in (
            ("\ud800", "text must be valid UTF-8"),
            (b"customer-secret-reference:\xff", "bytes must be valid utf-8"),
        ):
            with self.subTest(payload_type=type(payload).__name__):
                with self.assertRaisesRegex(ValueError, message) as raised:
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload)
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)
                self.assertNotIn("customer-secret-reference", str(raised.exception))

    def test_counts_normalize_unavailable_memoryview_errors(self):
        payload = memoryview(b"{}")
        payload.release()

        with self.assertRaisesRegex(
            ValueError, "^telemetry JSON byte buffer is unavailable$",
        ) as raised:
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload)

        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)

    def test_counts_do_not_echo_duplicate_telemetry_field_names(self):
        sensitive_field = "customer-secret-reference"
        payload = json.dumps({sensitive_field: "first"})[:-1]
        payload += f', "{sensitive_field}": "second"}}'

        with self.assertRaisesRegex(
            ValueError, "duplicate object field",
        ) as raised:
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json(payload)

        self.assertNotIn(sensitive_field, str(raised.exception))

    def test_counts_bound_json_telemetry_before_decoding(self):
        counts = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        )
        payload = counts.to_telemetry_json()
        padding = " " * (
            VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES
            - len(payload.encode("utf-8"))
        )
        maximum = padding + payload
        self.assertEqual(
            len(maximum.encode("utf-8")),
            VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES,
        )

        for encoded in (
            maximum,
            maximum.encode("utf-8"),
            bytearray(maximum, "utf-8"),
            memoryview(maximum.encode("utf-8")),
        ):
            with self.subTest(payload_type=type(encoded).__name__):
                self.assertEqual(
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(encoded),
                    counts,
                )

        for oversized in (
            " " + maximum,
            b" " + maximum.encode("utf-8"),
            bytearray(b" " + maximum.encode("utf-8")),
            memoryview(b" " + maximum.encode("utf-8")),
        ):
            with self.subTest(payload_type=type(oversized).__name__):
                with self.assertRaisesRegex(
                    ValueError,
                    f"{VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES} UTF-8 bytes",
                ):
                    VoicemailExpiryPurgeBatchCounts.from_telemetry_json(oversized)

    def test_counts_reject_non_utf8_text_before_decoding(self):
        with self.assertRaisesRegex(ValueError, "text must be valid UTF-8"):
            VoicemailExpiryPurgeBatchCounts.from_telemetry_json("\ud800")

    def test_counts_reject_non_utf8_byte_encodings_before_json_decoding(self):
        payload = VoicemailExpiryPurgeBatchCounts(
            discovered=0,
            purged=0,
            conflicted=0,
            missing=0,
            discovery_limit_reached=False,
        ).to_telemetry_json()

        for encoding in ("utf-16", "utf-32"):
            encoded = payload.encode(encoding)
            for value in (encoded, bytearray(encoded), memoryview(encoded)):
                with self.subTest(encoding=encoding, value_type=type(value)):
                    with self.assertRaisesRegex(
                        ValueError, "bytes must be valid utf-8",
                    ):
                        VoicemailExpiryPurgeBatchCounts.from_telemetry_json(
                            value
                        )

    def test_counts_reject_invalid_or_inconsistent_telemetry(self):
        valid = VoicemailExpiryPurgeBatchCounts(
            discovered=1,
            purged=0,
            conflicted=1,
            missing=0,
            discovery_limit_reached=False,
        ).as_telemetry()
        invalid = []
        for field, value in (
            ("schema_version", 2),
            ("unconfirmed", 0),
            ("follow_up_recommended", False),
            ("follow_up_action", "none"),
            ("follow_up_reasons", ("no_receipt",)),
        ):
            payload = dict(valid)
            payload[field] = value
            invalid.append(payload)
        missing_field = dict(valid)
        missing_field.pop("purged")
        invalid.append(missing_field)
        extra_field = dict(valid)
        extra_field["missing"] = 0
        invalid.append(extra_field)

        for telemetry in invalid:
            with self.subTest(telemetry=telemetry), self.assertRaises(ValueError):
                VoicemailExpiryPurgeBatchCounts.from_telemetry(telemetry)

    def test_report_rejects_incomplete_overlapping_or_reordered_outcomes(self):
        first = self.add_expiry("call-a", "a", 8_000)
        second = self.add_expiry("call-b", "b", 9_000)
        discovered = (first, second)
        invalid = (
            {"purged": (first,), "conflicted": (), "missing": ()},
            {"purged": (first,), "conflicted": (first,), "missing": (second,)},
            {"purged": (second, first), "conflicted": (), "missing": ()},
        )
        for outcomes in invalid:
            with self.subTest(outcomes=outcomes), self.assertRaises(ValueError):
                VoicemailExpiryPurgeBatchReport(
                    discovered=discovered,
                    **outcomes,
                )

    def test_report_validates_candidates_before_hashing_them(self):
        class ActiveCallSid(str):
            def __hash__(self):
                raise AssertionError("active call SID hashing must not run")

            def __eq__(self, other):
                raise AssertionError("active call SID comparison must not run")

        valid = self.add_expiry("call", "a", 8_000)
        invalid_candidates = (
            DueVoicemailExpiry(
                ActiveCallSid(valid.call_sid),
                valid.recording_sid,
                valid.snapshot,
            ),
            DueVoicemailExpiry(
                valid.call_sid,
                valid.recording_sid,
                VoicemailRecordingStatusSnapshot(),
            ),
        )
        for candidate in invalid_candidates:
            with self.subTest(candidate=type(candidate.call_sid).__name__), \
                    self.assertRaises(ValueError):
                VoicemailExpiryPurgeBatchReport(
                    discovered=(candidate,),
                    purged=(candidate,),
                    conflicted=(),
                    missing=(),
                )

    def test_unexpected_purge_errors_propagate(self):
        candidate = self.add_expiry("call", "a", 8_000)
        store = Mock()
        store.list_due_expiries.return_value = (candidate,)
        store.purge_expired_if_due.side_effect = RuntimeError(
            "synthetic purge failure"
        )

        with self.assertRaisesRegex(RuntimeError, "synthetic purge failure"):
            self.purge_batch(store=store)

    def test_both_adapter_capabilities_are_required_before_discovery(self):
        store = Mock(spec=["list_due_expiries"])
        with self.assertRaisesRegex(
            ValueError,
            "^store must provide a trusted callable purge_expired_if_due method$",
        ):
            self.purge_batch(store=store)
        store.list_due_expiries.assert_not_called()


if __name__ == "__main__":
    unittest.main()
