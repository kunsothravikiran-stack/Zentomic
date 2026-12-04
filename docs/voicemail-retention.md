# Voicemail retention worker

`purge_due_voicemail_recording_status_expiry_batch` composes bounded discovery
with conditional deletion for one retention-worker pass. It returns only
entries with confirmed atomic purge receipts and preserves discovery order.
The companion
`purge_due_voicemail_recording_status_expiry_batch_report` returns immutable
`discovered`, `purged`, `conflicted`, and `missing` partitions. Workers can use
those partitions for metrics without re-reading state that may have changed.
Direct report construction validates every identifier and scheduled tombstone
before hashing candidates, so malformed adapter values fail closed without
executing active string hash or equality hooks.
The clearer `no_receipt` alias exposes the legacy `missing` partition without
claiming that storage was observed to be absent. A `None` purge result provides
no atomic receipt, and the batch deliberately does not perform a follow-up read.
The `unconfirmed` view combines conflicted and no-receipt candidates while
restoring their original discovery order. Its matching scalar count lets a
worker publish the total unresolved work without merging outcome metrics itself.
Its immutable `counts` summary exposes scalar values for telemetry and a
matching `no_receipt` alias, plus a `discovery_limit_reached` flag. A true flag
means the bounded query filled its requested limit, so more due work may remain
and the worker can schedule another pass without treating the flag as proof of
backlog.

The counts and report also expose a `follow_up_recommended` scheduling hint. It
is true when discovery filled the batch, any candidate conflicted, or any purge
returned no receipt. This gives workers one conservative retry decision without
re-reading mutable state. It is only a scheduling hint: saturation does not
prove a backlog, and an unconfirmed candidate may disappear before the next
pass. The companion `follow_up_reasons` tuple identifies those conditions with
stable `discovery_limit_reached`, `conflicted`, and `no_receipt` reason codes in
that order. Workers can use the codes for metrics or choose different retry
delays without inspecting mutable candidate state.

The stable `follow_up_action` scheduling class saves workers from reimplementing
that decision. It is `none` when no follow-up is needed, `drain` when a fully
confirmed batch filled the discovery limit, and `retry` when any candidate is
unconfirmed. Retry takes precedence over saturation so a worker can apply
backoff instead of repeatedly selecting the same stale prefix. The helper does
not choose a delay or schedule work itself.

`as_telemetry()` on either the report or its counts returns a fresh,
JSON-compatible dictionary with the scalar outcomes and follow-up fields. It
uses the canonical `no_receipt` name and deliberately omits the legacy
`missing` alias, preventing new structured logs from implying that the worker
performed a storage read. Mutating the returned dictionary cannot change the
immutable report or counts.

Every telemetry dictionary includes `schema_version`. Consumers should branch
on that value before interpreting fields, allowing the telemetry contract to
evolve without silently changing the meaning of existing dashboards or worker
integrations. Version 1 is available as the
`VOICEMAIL_EXPIRY_PURGE_TELEMETRY_SCHEMA_VERSION` constant.

`VoicemailExpiryPurgeBatchCounts.from_telemetry()` provides the matching safe
ingress path for telemetry consumers. It accepts both direct telemetry and a
JSON-decoded object, rejects unknown schema versions or field sets, and verifies
that all derived follow-up fields agree with the scalar outcomes. This prevents
workers from scheduling against a corrupted or partially upgraded record. A
direct mapping is snapshotted only after its field iteration is bounded to one
entry beyond the schema, so a malformed adapter mapping cannot force an
unbounded field scan before rejection. Field names longer than the longest
versioned name are rejected before set hashing, also bounding work per field.
Iteration or value-access failures from a direct mapping are normalized to a
stable validation error without exposing adapter exception details in worker
logs. A direct `follow_up_reasons` sequence is length-checked against the
derived reasons before its elements are scanned, keeping validation work
bounded when an adapter supplies an oversized sequence. Direct count values
that cannot fit the serialized telemetry contract are rejected before outcome
arithmetic, preventing oversized adapter integers from driving unbounded work.
For serialized logs or queue records, `from_telemetry_json()` adds strict JSON
decoding: it accepts text or byte buffers while rejecting duplicate object
fields and non-standard constants such as `NaN` before applying the same schema
checks. Duplicate-field diagnostics do not echo attacker-controlled field
names, keeping malformed queue contents out of worker error logs. Malformed JSON
and decoder recursion exhaustion are normalized to a stable validation error
instead of exposing parser details. Invalid Unicode errors also suppress their
original exception context so byte fragments cannot appear in chained worker
logs.
Bytes, bytearray, and memoryview inputs must contain UTF-8 JSON; alternate
encodings are rejected instead of relying on the standard decoder's encoding
auto-detection. Accepting memoryview lets adapters pass buffer-backed records
without maintaining a separate conversion path. Released or otherwise
unavailable memoryviews are rejected with a stable validation error. Byte
buffer size and contents are read from the underlying buffer itself, so a
subclass cannot bypass the limit or replace the parsed data through Python
conversion hooks. Text inputs are likewise normalized through the built-in
string implementation before size checks and parsing, preventing a string
subclass from substituting alternate length, encoding, or conversion behavior.
It rejects inputs larger than 4,096 UTF-8 bytes before JSON decoding, keeping
malformed or hostile queue records from turning this small fixed-schema parser
into an unbounded memory consumer. The exported
`VOICEMAIL_EXPIRY_PURGE_TELEMETRY_MAX_BYTES` constant lets adapters apply the
same limit before handing records to the parser.
The matching `to_telemetry_json()` producer is available on both counts and
reports. It emits deterministic compact JSON with sorted fields, making
equivalent batches byte-for-byte comparable while preserving the versioned
schema. Producers can use it instead of maintaining their own serialization
settings. It applies the same 4,096-byte limit as the consumer, so an extreme
integer is rejected before decimal conversion and cannot expose an
interpreter-specific conversion failure or produce a record that the matching
parser would reject. Queue and object-storage adapters can use
`to_telemetry_json_bytes()` to receive that exact payload encoded as UTF-8
bytes without choosing an encoding themselves.

Reports validate that every discovered candidate appears in exactly one outcome
partition and that each partition preserves discovery order. Scalar summaries
likewise require nonnegative exact integers whose outcomes total the discovered
count. They also reject an empty batch marked as having reached a positive
discovery limit, preventing impossible worker telemetry from being published
silently.

The worker skips candidates without receipts and conflicting candidates. This
lets concurrent cleanup, deadline extension, and retention-hold work proceed
without one stale observation blocking unrelated entries. Unexpected adapter
or validation errors still propagate. The batch is not a transaction, so an
error can occur after earlier candidates were purged successfully.

The caller must provide a fresh trusted `now_ms` and an already authorized
workspace. Provider-media deletion, policy decisions, logging, retries, and
network access remain outside the helper. Every purge still compares the exact
discovered tombstone version and deadline atomically before deletion.
