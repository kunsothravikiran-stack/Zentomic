# Zentomic

Modern business IVR and AI call routing, intended for Python AWS Lambda,
API Gateway, DynamoDB, Twilio, and OpenAI.

## Navigation

- [Local development](#local-development): run the offline tests and health smoke check.
- [Routing and voice helpers](#routing-and-voice-helpers): business hours, collection, budgets, TwiML, and intent policies.
- [Webhook decoding](#offline-webhook-form-decoding) and [authentication](#injected-webhook-signature-gate).
- [Packaging and integration tests](#packaging-and-integration-tests).
- [Repository layout](#layout) and [development boundaries](#development-boundaries).

## Current scope

This repository starts with an offline, dependency-free Python scaffold. It is
not an export of an existing production service. There are no cloud resources,
deployment workflows, credentials, telephony operations, or AI API calls here.

Implemented: a Lambda-compatible `/health` liveness endpoint supporting GET,
HEAD, and OPTIONS with API Gateway REST API (v1) and HTTP API (v2) proxy events.
GET returns `{"status":"ok","service":"zentomic","version":"0.1.0"}` without
checking external services. The version is read from the package's single
version source so operators can confirm which release is serving traffic.
Successful GET and HEAD responses also expose it in the
`X-Zentomic-Version` header, with `Access-Control-Expose-Headers` allowing
cross-origin browser monitors to read the release identifier. When AWS Lambda
supplies an invocation ID, every response also exposes it as
`X-Zentomic-Request-Id` so operators can correlate a probe with the matching
Lambda invocation without returning request contents. HEAD
supports body-free liveness probes with the same status and headers as GET, following
[HTTP HEAD semantics](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.3.2).
Its proxy `body` is an empty string, including for unknown or invalid paths in
supported proxy formats. OPTIONS returns a body-free 204 preflight response for
`/health` with the allowed methods and the endpoint's static CORS policy. Other
paths return 404; other methods on `/health` return 405 with
`Allow: GET, HEAD, OPTIONS`. Method names are case-sensitive. Unsupported event
versions return 400. Request contents are not logged or reflected in responses.
Every JSON response includes `X-Content-Type-Options: nosniff` alongside its
explicit content type; the 204 response omits representation metadata and fixes
`Content-Length` at zero.

## Local development

Use Python 3.12 or newer. No package installation, accounts, or secrets required.
From the repository root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m unittest -v
python -m compileall -q zentomic tests
python -m zentomic
```

Optionally install the package to expose the same local runner as the
`zentomic` command:

```sh
python -m pip install --no-deps .
zentomic
zentomic --version
```

The installed command has the same synthetic default event, replay options,
privacy boundaries, and exit codes described below. CI installs the package
without runtime dependencies and runs this command outside the checkout, which
catches missing package files and broken console-entry-point metadata.
`zentomic --version` prints the distribution version from the package's single
version source without reading an event or invoking the handler. Pip uses an
isolated environment for the `setuptools` build requirement declared in
`pyproject.toml`.

On Windows PowerShell, create the environment with `py -3 -m venv .venv`
and activate it with `.venv\Scripts\Activate.ps1`. The remaining `python`
commands are the same. The last command invokes a synthetic health request
locally and prints the proxy response; it does not start a server or use the
network.

To replay a synthetic API Gateway event through the same local health handler,
pipe a UTF-8 JSON object to `python -m zentomic --stdin`. For example, in Bash:

```sh
printf '%s' '{"httpMethod":"HEAD","path":"/health"}' | python -m zentomic --stdin
```

REST v1 and HTTP v2 use the existing handler contracts. Standard output contains
only the proxy response, including 400/404/405 responses; these successful
replays exit 0. Invalid JSON, duplicate object keys, non-JSON numeric constants,
decimal/exponent numbers that overflow Python's finite float range (such as
`1e400`), non-object input, read errors, or input over 64 KiB produce a generic diagnostic
on standard error and exit 2 without invoking the handler. The size limit is in
UTF-8 bytes and includes whitespace and an optional leading UTF-8 byte-order
mark (BOM). UTF-8 files saved with a BOM replay identically to BOM-free input;
UTF-16/UTF-32 files and repeated or misplaced BOMs before the object are rejected.
Decoded object keys and string values, including nested arrays and objects, must
also be UTF-8 encodable. Escaped lone surrogates are rejected before invocation;
valid JSON surrogate pairs (such as emoji) and literal backslash text are preserved.
Numbers otherwise use standard Python JSON integer/float decoding, including
floating-point rounding and underflow; replay is not a lossless numeric decoder.
Use synthetic events only, not exported
production requests or credentials. This is a local handler invocation, not an
HTTP server, API Gateway emulator, or voice webhook adapter. Without `--stdin`,
the existing smoke request is unchanged unless a file is selected below.

To replay a saved synthetic event without shell-pipeline encoding conversions,
use `python -m zentomic --event-file synthetic-event.json`. Quote paths with
spaces. The file is opened read-only in binary mode and closed after a bounded
read; standard input is not read. The same UTF-8/BOM, JSON, byte-limit, response,
and exit-code rules apply. Missing or unreadable files return the same generic
input diagnostic without printing the path. `--event-file` and `--stdin` cannot
be combined. Use trusted local regular files, not device paths or named pipes;
this reader has no I/O timeout. Neither option starts a server or contacts AWS.

For a script that should fail on handler HTTP errors, add `--fail-on-http-error`
to either replay source or the default smoke command. It exits 1 when the
handler returns status 400 or higher, but still prints the same complete proxy
response to standard output, without an extra standard-error diagnostic.
Malformed or unreadable input still exits 2 before invoking the handler;
successful HTTP responses exit 0. Without the flag, replay exit codes are
unchanged. For example, this synthetic missing route prints a 404 response
and exits 1:

```sh
printf '%s' '{"httpMethod":"GET","path":"/missing"}' | python -m zentomic --stdin --fail-on-http-error
```

The test directory is an importable package, so default discovery from the
repository root (`python -m unittest` or `python -m unittest discover`) runs
the full offline suite. Explicit discovery with `python -m unittest discover
-s tests -v` remains supported. A discovery regression test checks that every
`test_*.py` module is included, preventing a misleading empty test run.

The suite also runs each README Python example in a separate namespace with
an empty environment and socket creation blocked, so examples include their
own imports. The adapter sketch marked `# example: compile-only` is checked
for syntax but not executed because it requires trusted configuration and
session state. These checks are not a sandbox for untrusted documentation and
do not validate live integrations. Run just these checks with
`python -m unittest tests.test_readme -v`.

The future Lambda entry point is `zentomic.handler.lambda_handler`.

For a guarded run of the entire suite, use `python -m tests`. This clears the
inherited environment and blocks common Python socket creation, connection,
and DNS entrypoints (including native reverse lookup via `socket.getnameinfo`)
during both discovery and execution. It exits nonzero on
test failures or empty discovery. Existing unittest commands remain supported.
The guard catches accidental network use; it is not a security sandbox and
does not isolate subprocesses, native libraries, or previously captured socket
handles. Tests can also override its mocks. No live integration checks run.

To keep the same guard while working on a specific feature, supply one or more
dotted unittest module, class, or method names. For example:

```sh
python -m tests tests.test_handler tests.test_cli
python -m tests tests.test_handler.HandlerTests
python -m tests tests.test_handler.HandlerTests.test_health_supports_both_proxy_formats
```

Only the selected tests run; their loading and execution stay inside the guard.
Missing modules, classes, or methods fail with a nonzero exit status, as does a
selection containing no tests. Names are trusted local test selectors, not file
paths or shell patterns. A focused pass does not replace the full suite before
committing. With no names, `python -m tests` still discovers the entire suite.

For a shorter feedback loop while fixing a failure, add `-f` or `--failfast`,
for example `python -m tests --failfast tests.test_handler tests.test_cli`.
It stops after the first test failure or error and exits 1; skips and successes
do not stop the run. The same option works with full discovery. Loading and
execution remain guarded, and the environment/socket patches are restored on
exit. Without the flag, the runner continues collecting failures as before.
A stopped run has not checked the remaining tests; run the full suite before
committing.

### Offline keypad demo

Try a complete local menu walkthrough without credentials or a server:

```sh
python -m zentomic.demo
python -m zentomic.demo 2
python -m zentomic.demo 8 8 8
python -m zentomic.demo 9
```

The default demonstrates silence, a reprompt, and selection of `demo-sales`.
The other commands select `demo-support`, exhaust three attempts and fall back
to `demo-reception`, or explicitly hang up. Positional arguments are synthetic
keypad inputs in order. Unprovided inputs become silence; processing stops on
route, fallback, or hangup, with at most three attempts. Supplied input is not
echoed in the JSON output. Use synthetic values only, since command arguments
can remain in shell history and process listings.

Output shows decisions, attempt counts, and locally rendered collection or
hangup TwiML. Routing stops at an opaque demo target: there is no phone-number
lookup, dialing, speech recognition, AI call, HTTP server, or network access.
The demo does not authenticate callbacks, persist state, or model concurrency
and is not a production adapter. The existing health smoke command is unchanged.

### Offline forwarding-result demo

Walk through the existing Number forwarding outcome policy after selecting
the fixed `demo-sales` target:

```sh
python -m zentomic.demo --dial-result completed
python -m zentomic.demo --dial-result busy --dial-result completed
python -m zentomic.demo --dial-result no-answer --dial-result failed
```

These end the first attempt, allow one reception fallback and then end, or
end after the fallback also fails. Each consumed synthetic `DialCallStatus`
must be exactly `busy`, `no-answer`, `failed`, `completed`, or `canceled`.
The first three allow one `demo-reception` fallback; `completed` and `canceled`
hang up immediately. No result proves that a human answered or a task succeeded.

JSON shows `await-dial-result` with an opaque target, any fallback decision,
and locally rendered hangup TwiML. With only `--dial-result busy`, the fallback
remains pending: missing results never become an assumed failure or success.
At most two results are consumed, stopping on hangup and ignoring later inputs.
An invalid consumed result exits 2 with a generic diagnostic and no partial
JSON. This mode cannot be mixed with digits, `--intent`, `--classifier-response`,
or `--speech`. Existing collection demos remain unchanged.

This is a separate synthetic walkthrough, not a continuation of a real call or
an authenticated callback replay. It does not resolve phone numbers, dial,
persist fallback state, deduplicate events, or enforce call-wide budgets.
Use synthetic arguments only; shell history and process listings can retain
them. The underlying `resolve_dial_result` policy is shared with adapter tests.

### Offline call-status replay

Replay synthetic lifecycle observations for one call leg, including duplicate
and delayed callbacks, without a provider or persisted session:

```bash
python -m zentomic.demo --call-status in-progress --call-status ringing --call-status completed --call-status queued
```

Each `observe-call-status` step reports the retained `status`, whether it
`changed`, and whether it is `terminal`. It also includes `previous_status`
(null before the first observation unless an initial state is supplied) and
the validated `incoming_status`. These distinguish a duplicate from a delayed
or conflicting observation even when all three have `changed: false`. For
example, `previous_status: "in-progress"`, `incoming_status: "ringing"`, and
`status: "in-progress"` show a delayed observation that did not regress state.
Only allowlisted lifecycle values are returned, never arbitrary callback data.
In this example the retained states
are `in-progress`, `in-progress`, `completed`, `completed`. The shared
`advance_call_status` policy prevents active-state regression and preserves
the first terminal outcome. Replay continues after terminal observations;
unknown statuses, even later in the sequence, fail with exit 2 and no partial
JSON. Use synthetic fixtures only. This mode cannot be combined with keypad,
intent, classifier, speech, or forwarding-result inputs.

To replay callbacks against an already observed synthetic state, supply
`--initial-call-status` together with at least one `--call-status`:

```sh
python -m zentomic.demo --initial-call-status in-progress --call-status ringing --call-status completed
```

This retains `in-progress` with `changed: false`, then accepts `completed`
with `changed: true`. An initial terminal state remains unchanged, even for
conflicting terminal observations. The initial value adds no output step and
is validated before observations are consumed; an invalid value exits 2 with
no partial JSON. Omitting it still starts without a stored observation. This
option supplies a fixture only, not a session lookup or checkpoint restore.

This demonstrates application-state policy, not provider event ordering.
It emits no TwiML, performs no cleanup, and does not authenticate callbacks,
bind call legs, persist state atomically, or provide idempotency. Neither
`changed` nor `terminal` authorizes a side effect. A real adapter must enforce
those boundaries separately.

### Offline intent confirmation demo

Exercise a pending intent's separate confirmation step with the same local demo:

```sh
python -m zentomic.demo --intent sales 1
python -m zentomic.demo --intent support 2
python -m zentomic.demo --intent sales
python -m zentomic.demo --intent support 9
```

These confirm sales, decline support in favor of reception, exhaust three
silent attempts and fall back, or hang up. `--intent` accepts only the fixed
synthetic labels `sales` and `support`. Unlike the default keypad walkthrough,
omitting digits in this mode never supplies a successful selection. Invalid
digits and silence retry up to three attempts; `1` confirms, `2` declines,
and `9` ends the simulation. JSON includes only fixed prompts, decisions,
attempt counts, and opaque demo targets, not supplied keypad input.

This starts after classification with a synthetic pending label. It does not
transcribe, call an AI model, authenticate or persist confirmation, or dial a
destination. Production confirmation must use trusted call-session state,
not a caller's choice of label. Use synthetic command arguments only; the same
shell-history and process-list privacy caveats apply. Existing keypad demo
commands are unchanged.

To include admission of synthetic classifier output before confirmation, use
the mutually exclusive `--classifier-response` mode (Bash examples):

```sh
python -m zentomic.demo --classifier-response '{"intent":"sales"}' 1
python -m zentomic.demo --classifier-response '{"intent":"support"}'
python -m zentomic.demo --classifier-response '{"intent":"unknown"}' 1
```

These confirm sales, fall back after three silent confirmation attempts, and
immediately fall back on an unknown label. The existing strict classifier
parser admits only an exact, allowlisted `intent` object within its 4096-byte
limit. Malformed responses, duplicate fields, extra fields (including a claimed
`confirmed` value), and unknown labels fall back without consuming any keypad
input. Such fallback has zero confirmation attempts and no collection prompt.
Accepted labels use the same bounded confirmation policy above; model output
alone never authorizes routing. Raw responses are not included in output.
This mode takes synthetic fixtures, not live model output, and adds no model
call, transcription, authenticated state, persistence, or dialing. Use synthetic
arguments only because shell history and process listings can retain them.

### Offline speech-to-confirmation demo

Prepend speech-result admission to the classifier fixture with repeatable
`--speech` arguments (Bash examples):

```sh
python -m zentomic.demo --speech 'synthetic sales request' --classifier-response '{"intent":"sales"}' 1
python -m zentomic.demo --speech '' --speech 'synthetic support request' --classifier-response '{"intent":"support"}' 2
python -m zentomic.demo --speech '' --classifier-response '{"intent":"sales"}' 1
```

These admit speech and confirm sales, retry silence then decline support,
or exhaust speech collection without parsing the classifier fixture or
consuming confirmation digits. Missing speech results become silence. The
existing speech policy rejects blank, malformed, non-UTF-8-encodable, or
over-2000-character results. Speech consumption stops at the first admitted
result or three attempts. An admitted result on attempt three can still
proceed to a separate three-attempt confirmation budget; missing confirmation
digits never imply consent. `--speech` requires `--classifier-response` and
cannot be used with `--intent`.

Preview synthetic recognition vocabulary with repeatable `--speech-hint`
arguments, or the keyword-only `hints` option on `simulate_speech`:

```sh
python -m zentomic.demo --speech-hint 'sales' --speech-hint 'technical support' --speech '' --speech 'synthetic request' --classifier-response '{"intent":"support"}' 1
```

Hints follow the [speech renderer's validation](#offline-speech-collection-renderer):
at most 500 nonblank single-line XML phrases, each at most 100 characters,
without commas or ASCII control characters. Order and duplicates are preserved
in the initial and retry collection XML, never in confirmation XML. Omitted
hints preserve existing output. Invalid hints exit 2 without partial JSON or
echoing the phrases. `--speech-hint` requires `--speech`; it cannot configure
keypad, classifier-only, hours, lifecycle, or dialing demos. The vocabulary
does not change admission, classifier fixtures, target choices, or confirmation
requirements. Use synthetic public vocabulary only: hints appear in output,
shell history, and process listings. This previews XML, not recognition quality
or provider/model compatibility, and sends nothing to a provider.

Preview an explicit recognition locale with `--speech-language` or the
keyword-only `language` option on `simulate_speech`:

```sh
python -m zentomic.demo --speech-language en-IN --speech 'synthetic request' --classifier-response '{"intent":"support"}' 1
```

The locale uses the same exact project allowlist as the speech renderer:
`en-US`, `en-GB`, `en-IN`, `es-US`, `es-ES`, or `hi-IN`. The default remains
`en-US`. Invalid locales exit 2 without partial JSON. `--speech-language`
requires `--speech` and cannot configure any other demo. It changes only the
speech Gather `language` attribute, including retries; it does not translate
the English prompt, alter classifier fixtures or intents, select a model,
change confirmation prompts, or perform automatic language detection. Verify
locale, hints, model, voice, and region compatibility before live integration.

Preview how long speech collection waits for an utterance to begin with
`--speech-input-timeout` or the keyword-only `input_timeout` option on
`simulate_speech`:

```sh
python -m zentomic.demo --speech-input-timeout 8 --speech '' --speech 'synthetic request' --classifier-response '{"intent":"support"}' 1
```

The value is an integer from 1 through 60 seconds; the default remains 5. The
same value is reused for every speech retry and never changes the separate
keypad confirmation timeout. Invalid values exit 2 without partial JSON or
reflecting the supplied value. `--speech-input-timeout` requires `--speech`
and cannot configure another demo. This setting changes only the rendered
`timeout` attribute. It does not run a timer, cap the whole Gather or call, or
change the pause that ends an utterance.

Preview an explicit provider profanity-redaction preference with
`--speech-profanity-filter` or the keyword-only `profanity_filter` option on
`simulate_speech`:

```sh
python -m zentomic.demo --speech-profanity-filter false --speech '' --speech 'synthetic request' --classifier-response '{"intent":"support"}' 1
```

Accepted CLI values are exact lowercase `true` and `false`. Omitting the option
leaves the `profanityFilter` attribute out of the XML, preserving existing
provider/default behavior. An explicit value is reused for speech retries and
never appears on keypad confirmation. The setting changes only provider
transcription redaction policy. This offline demo neither recognizes nor
rewrites the synthetic transcript. Compatibility depends on the selected
language and model; verify both against the current Twilio Gather reference
before live use. `--speech-profanity-filter` requires `--speech` and cannot
configure another demo.

Preview a stable generic recognition model with `--speech-model` or the
keyword-only `speech_model` option on `simulate_speech`:

```sh
python -m zentomic.demo --speech-model phone_call --speech '' --speech 'synthetic request' --classifier-response '{"intent":"support"}' 1
```

The project allowlist is `default`, `numbers_and_commands`, and `phone_call`.
Omitting the option leaves `speechModel` out of the XML, preserving provider
selection and existing output. One explicit model is reused for speech retries
and never appears on keypad confirmation. Invalid or unsupported names exit 2
without partial JSON or reflecting the supplied value. This offline preview
does not run recognition, choose a provider, or guarantee compatibility with
the selected language, hints, or profanity policy. Check the current Twilio
Gather reference before live use. `--speech-model` requires `--speech`.

Preview fixed pause detection or the provider's automatic first-pause behavior
with `--speech-timeout` or the keyword-only `speech_timeout` option on
`simulate_speech`:

```sh
python -m zentomic.demo --speech-timeout auto --speech '' --speech 'synthetic request' --classifier-response '{"intent":"support"}' 1
```

The value is an integer from 1 through 60 seconds or exact lowercase `auto`;
the default remains 2. The same value is reused for every speech retry and
never appears on keypad confirmation. Invalid values exit 2 without partial
JSON or reflecting the supplied value. `--speech-timeout` requires `--speech`
and cannot configure another demo. This setting changes only the rendered
`speechTimeout` attribute. It does not cap the whole Gather or call, transcribe
speech, run a timer, or guarantee provider behavior. Verify the selected
recognition model's support before live integration.

Preview confidence-gated admission with `--speech-minimum-confidence` and one
`--speech-confidence` fixture for each `--speech` fixture:

```sh
python -m zentomic.demo --speech-minimum-confidence 80 --speech 'synthetic first request' --speech-confidence 0.79 --speech 'synthetic second request' --speech-confidence 0.80 --classifier-response '{"intent":"support"}' 1
```

The threshold is a canonical integer percentage from 0 through 100. Add
`--speech-require-confidence` to make a missing score use the same finite retry
budget, or use that flag by itself to require any valid bounded score. Scores
follow the speech policy's bounded decimal format from 0 through 1 and align
with speech attempts in argument order. An explicit low or malformed score
retries without appearing in JSON; a missing score remains admissible by
default because Twilio does not guarantee the field. When any score fixtures
are supplied, their count must match `--speech` exactly. Scores require a
threshold or the presence requirement, and all confidence options require
`--speech`. Invalid thresholds exit 2 without partial JSON or
reflecting the value. The keyword-only `confidences` and
`minimum_confidence_percent` and `require_confidence` options expose the same
synthetic behavior on
`simulate_speech`. This does not measure recognition quality, authenticate a
caller, or make confidence sufficient for routing or confirmation.

Preview trusted transcript admission policy with `--speech-min-characters`,
`--speech-max-characters`, `--speech-min-bytes`, `--speech-max-bytes`,
`--speech-min-words`, `--speech-max-words`, `--speech-min-lines`,
`--speech-max-lines`, `--speech-require-alphanumeric`,
`--speech-require-letter`, `--speech-require-printable`, or the matching
keyword-only options on `simulate_speech`:

```sh
python -m zentomic.demo --speech-min-characters 3 --speech-max-characters 80 --speech-min-bytes 3 --speech-max-bytes 320 --speech-min-words 2 --speech-max-words 12 --speech-min-lines 1 --speech-max-lines 1 --speech 'synthetic request' --classifier-response '{"intent":"support"}' 1
```

Use `--speech-require-alphanumeric` to retry punctuation-, symbol-, or
combining-mark-only recognition results before classification. The check uses
Unicode letter and number semantics, so it does not restrict speech to ASCII.
Use the stricter `--speech-require-letter` when numeric-only recognition should
also retry. Use `--speech-require-printable` to retry transcripts containing
line separators, invisible controls or format characters, while retaining
ordinary Unicode letters, numbers, punctuation, and emoji. All three flags are
opt-in and require speech mode.

Minimum and maximum character values are canonical integers from 1 through
2000, and the minimum cannot exceed the maximum. The minimum counts characters
after trimming surrounding Unicode whitespace. Minimum and maximum byte values
are canonical integers from 1 through 8000, and the minimum cannot exceed the
maximum. The byte minimum measures the trimmed content while the byte maximum
includes surrounding whitespace. Minimum and maximum word values are from 1
through 1000, and the minimum cannot exceed the maximum. The minimum character
count must also fit within the byte ceiling. Because adjacent nonempty words
require at least one separating whitespace character, minimum word and byte
counts must fit within the character and byte ceilings. Minimum and maximum
line values are canonical integers from 1 through 2000, and the minimum cannot
exceed the maximum. Required word and line separators may share Unicode
whitespace, but their combined minimum must fit within the character and byte
ceilings. Contradictory policy is
rejected before collection begins
instead of consuming the retry budget. Speech outside any configured bound
follows the same finite retry/fallback budget and is never
returned in JSON. Defaults preserve every previously valid transcript. Maximum
character and byte limits include surrounding whitespace; words are nonempty
segments separated by Unicode whitespace. Line counts use Python's Unicode
line-boundary rules.
Byte length is measured after strict UTF-8
encoding. Limits are reused across retries and never change collection XML or
keypad confirmation. Invalid values exit 2 without partial JSON or reflecting
the value. All nine policy flags require `--speech`. These are local admission
and classifier-input bounds, not provider recording, model token, cost, or
whole-call limits. Word counts are not token counts and do not segment languages
without whitespace.

This mode adds a `stage` field (`speech` or `confirmation`) so attempt counts
are not confused across stages. A `classify` decision means speech was admitted,
not that a model ran. The supplied fixture is parsed next and need not match
the transcript's meaning. An invalid fixture falls back at confirmation stage
with zero attempts. Raw transcripts, classifier responses, and digits are not
returned. Existing modes retain their output format. This is still a synthetic
offline demonstration, not speech recognition, a model, authenticated session
state, persistence, or a whole-call budget. Use synthetic arguments only due
to shell-history and process-list exposure; no real calls or messages occur.

## Routing and voice helpers

Also implemented: a pure single-symbol IVR menu resolver. It selects an opaque
target identifier for the twelve DTMF symbols `0` through `9`, `*`, and `#`,
with an explicit fallback for missing, malformed, or unmapped input. It does
not dial or expose a new endpoint.

```python
from zentomic.routing import resolve_dtmf

target = resolve_dtmf(
    "2",
    {"0": "reception", "1": "sales", "2": "support"},
    fallback_target="reception",
)
assert target == "support"
```

Menus may be empty or contain up to twelve single DTMF symbol keys. The resolver
examines at most thirteen keys and rejects an oversized mapping before copying
its values. Targets and the required fallback must be nonblank UTF-8 strings
of at most 256 bytes;
invalid configuration raises `ValueError` before selecting a route. Input is
not trimmed or coerced, so
multi-symbol values, whitespace, Unicode digits, and non-DTMF characters use
the fallback.
The resolver does not log input, mutate the menu, or access the environment or
network. Identifiers are returned unchanged. A future integration must load an
authorized workspace's menu and resolve its targets within that same workspace;
this helper does not perform authentication or workspace authorization.

Target validation is shared by keypad, business-hours, confirmed-intent, and dial-result
policies, including their collection and speech helpers. Surrogate code points
and values over 256 UTF-8 bytes are rejected before a decision, even in an
unused route or a fallback that would not be selected. Oversized values are
rejected before whitespace scanning or encoding. This avoids carrying an
unbounded or unusable identifier into future session persistence. Valid Unicode
identifiers within the byte limit, including their whitespace and normalization
form, are preserved exactly. This is an application-level bound, not database
key validation, persistence, or workspace authorization.

### Business-hours routing

`resolve_business_hours_target` chooses an opaque team or after-hours target
from trusted workspace-local weekday/minute coordinates. Monday is 0, Sunday
is 6; each day contains up to 24 `(start, end)` minute windows. Starts are
inclusive, ends exclusive, and 1440 represents the end of a day. Missing days
and empty daily lists mean closed. Unordered and overlapping windows form a union.
The complete schedule and both targets are validated even when the active day
already matches. Input collections are snapshotted with bounded iteration.

```python
from zentomic.business_hours import resolve_business_hours_target

# Synthetic workspace hours: Monday split shift, Tuesday through Friday 9-5.
hours = {0: [(540, 720), (780, 1020)]}
hours.update({day: [(540, 1020)] for day in range(1, 5)})
config = dict(open_target="demo-team", closed_target="demo-voicemail")
assert resolve_business_hours_target(
    hours, weekday=0, minute_of_day=600, **config,
) == "demo-team"
assert resolve_business_hours_target(
    hours, weekday=0, minute_of_day=720, **config,
) == "demo-voicemail"
assert resolve_business_hours_target(
    hours, weekday=6, minute_of_day=600, **config,
) == "demo-voicemail"
```

Split overnight windows across days, including Sunday/Monday: for example
`{6: [(1320, 1440)], 0: [(0, 120)]}` means Sunday 10 PM to Monday 2 AM.
Equal/reversed endpoints are configuration errors, not overnight shorthand.
The helper does not read a clock or timezone database. An adapter must derive
fresh coordinates from a trusted clock converted to the configured workspace
timezone, never callback fields or the server's default timezone. Both copies
of a repeated local minute during a DST fallback follow the same schedule;
date-specific exceptions require the datetime adapter below. Precision is one
minute, so 9:00:59 is inside a window starting at 9:00.

`resolve_business_hours_target_at` supplies that conversion for an explicit
timezone-aware `datetime` and an authorized IANA workspace timezone name.
It never samples a clock, trusts callback time fields, or infers the host timezone.
The caller must obtain a fresh trusted instant, preferably UTC. Conversion goes
through UTC even for same-zone inputs, so absolute instants determine DST folds
and gaps. Both occurrences of a repeated minute have the same weekly policy;
skipped minutes never match. Optional `date_overrides` supply exact workspace-local
dates for holiday closures or special opening hours; no holiday calendar is fetched.

```python
from datetime import datetime, timezone
from zentomic.business_hours import resolve_business_hours_target_at

assert resolve_business_hours_target_at(
    {0: [(540, 1020)]},
    instant=datetime(2026, 1, 5, 14, tzinfo=timezone.utc),
    timezone_name="America/New_York",
    open_target="demo-team", closed_target="demo-voicemail",
) == "demo-team"  # Monday 9 AM Eastern, not 2 PM local server time.
```

An override replaces the whole local day's weekly schedule, rather than adding
to it. Use an empty list to close a date, or up to 24 minute windows for special
hours. Missing dates use the weekly schedule. Keys must be exact `date` objects
(not strings or `datetime` objects); dates do not repeat annually. At most 366
dates are accepted. Every override and the entire weekly policy are validated,
including inactive entries, before any result is returned. Split overnight
exceptions across both dates. UTC dates are not used to select the exception.

```python
from datetime import date, datetime, timezone
from zentomic.business_hours import resolve_business_hours_target_at

assert resolve_business_hours_target_at(
    {day: [(0, 1440)] for day in range(5)},  # Synthetic all-day weekday hours.
    instant=datetime(2026, 1, 1, 1, tzinfo=timezone.utc),
    timezone_name="America/New_York",
    date_overrides={date(2025, 12, 31): []},
    open_target="demo-team", closed_target="demo-voicemail",
) == "demo-voicemail"  # Still December 31 in the workspace.
```

The standard-library `zoneinfo` module reads the runtime's local timezone
database, or separately installed `tzdata` if present. This package does not
bundle or download timezone data. Ensure the configured zones are available
in the eventual runtime and keep that data current. Missing/invalid/unreadable
zones, naive datetimes, and overflowing conversions raise `ValueError` without
a silent UTC fallback. Local timezone-file lookup failures (including permission
errors, filesystem name limits, and truncated TZif binary headers) use the same
sanitized timezone error without exposing local paths. They occur before
authentication or claim consumption in
the claimed-event helper, so the step remains retryable after configuration or
runtime data is repaired. Configuration errors must not be treated as permission
to route to an open target. Offline tests exercise installed timezone data,
seasonal offsets, DST transitions, and day/week/year rollover. Filesystem-failure
regressions inject synthetic OS errors and parse truncated in-memory TZif
fixtures; they do not validate a deployed Lambda's timezone database or clock
freshness.

Preview a fixed synthetic schedule from the command line without writing a
Python script:

```sh
python -m zentomic.demo --business-hours-at 2026-01-05T14:00:00Z --business-hours-at 2026-01-05T22:00:00Z
```

This prints ordered `route` decisions for `demo-team` then `demo-voicemail`.
The fixture uses `America/New_York`, Monday-Friday 09:00 inclusive to 17:00
exclusive, and a full-day closure on January 1, 2026. Repeat the option for
independent samples; use explicit aware ISO datetimes with `Z` or a UTC offset.
Local zoneinfo data is required. No current clock or workspace configuration
is read. Invalid/naive instants, unavailable zones, and conversion overflow
exit 2 with no partial JSON output. This mode cannot be mixed with keypad,
speech, classifier, intent, dialing, or lifecycle inputs. Output includes only
synthetic targets, not the supplied timestamps. It does not authenticate,
claim callbacks, persist state, render TwiML, or contact providers.

To preview the same fixture in another workspace timezone, add
`--business-hours-timezone` with a locally available IANA zone. For example,
this sample is Monday 09:00 in Kolkata and selects `demo-team`:

```sh
python -m zentomic.demo --business-hours-at 2026-01-05T03:30:00Z --business-hours-timezone Asia/Kolkata
```

The selected zone applies to every sample, including seasonal offsets and the
January 1 closure's local date. Hours and targets remain the fixed demo fixture;
this does not load a workspace or change production configuration. The option
requires `--business-hours-at`. An empty, invalid, or unavailable explicit zone
exits 2 without selecting the default, echoing the zone, or printing partial
JSON. Omitting it preserves New York behavior. The Python helper also accepts
the keyword-only `timezone_name` argument. Empty Python sample iterables still
produce no decisions without resolving any zone.

Targets remain unchanged workspace-local identifiers, not phone numbers or
authorization to dial. Authenticate and bind the call, deduplicate the step,
check terminal state and call budgets, and authorize the selected target
before acting. This policy does not persist, render TwiML, start a service,
or connect to telephony. Its tests use synthetic schedules only.

`resolve_claimed_business_hours_event` in `zentomic.business_hours_event`
composes the datetime policy with the existing authenticated atomic-claim
boundary. It validates the complete schedule, date overrides, timezone and
targets before invoking dependencies. It then authenticates the callback,
binds its account/call, and claims the trusted workspace/call/step key before
returning the precomputed target. Callback fields cannot choose the clock,
zone, schedule, target or claim key. Validator/claimer mutations cannot rewrite
that policy snapshot. Invalid configuration or authentication does not consume
the step; replay, storage failure or a nonboolean claim result returns no target.

This is an **as-of-time decision**, not a fresh-clock or current-step check.
The caller supplies an authorized configuration/session snapshot and a fresh
aware `instant`; authentication or storage latency can cross a schedule
boundary. Enforce clock freshness, terminal state, budgets and current-step
authorization externally, and authorize the selected destination before acting.
Related session updates still need transactional persistence. A consumed claim
does not prove downstream delivery, so failures after claiming require explicit
recovery rather than executing the same effect again. The helper constructs no
storage, signature validator or SDK and only invokes injected dependencies.
Its offline tests use fake signature validation and process-local claims across
REST v1/HTTP v2 plain/base64 callbacks; they do not verify real Twilio signatures,
distributed persistence, clock freshness, deployment or telephony delivery.

### Bounded input retries

`resolve_gather` wraps the single-symbol resolver with a finite collection
budget. This lets a future IVR adapter reprompt on silence or invalid symbols
without trapping callers in an endless menu:

```python
from zentomic.gather import resolve_gather

decision = resolve_gather(
    None,
    {"0": "reception", "1": "sales"},
    fallback_target="reception",
    attempts=0,
    max_attempts=3,
)
assert (decision.action, decision.target, decision.attempts) == ("retry", None, 1)
```

`attempts` counts completed collections before this input, including silence;
the immutable result includes the updated count. Configured symbols return
`route`, including a key explicitly mapped to reception. Missing, malformed,
or unmapped symbols return `retry` with no target until the last allowed attempt,
then `fallback`. Valid input on the last attempt still routes. An already
exhausted budget always falls back and leaves the count unchanged. Counts must
be nonnegative integers and the maximum must be a positive integer (default 3);
booleans are rejected. All menu configuration is validated even after exhaustion.

An optional `hangup_digit` lets callers explicitly end an active menu:

```python
from zentomic.gather import resolve_gather

decision = resolve_gather(
    "9", {"0": "reception", "1": "sales"},
    fallback_target="reception", attempts=0, hangup_digit="9",
)
assert (decision.action, decision.target, decision.attempts) == ("hangup", None, 1)
```

The default `None` leaves all existing routing behavior unchanged. A configured
hangup key must be an unused single DTMF symbol (`0` through `9`, `*`, or `#`);
overlap with a route is an error, not a precedence rule. Input matches exactly
without normalization. Hangup consumes one attempt, including on the last allowed
collection. An already exhausted budget still falls back without incrementing
or acting on the symbol. Invalid configuration is rejected in either case.
Use trusted menu configuration and mention the exit key in the collection
prompt. For `hangup`, a future adapter must persist the terminal decision and
return `render_hangup()` (described below), never reprompt or dial the fallback.
This decision alone does not end a real call or provide replay protection.

This helper does not expose an endpoint, generate TwiML, or persist state.
Before using it with real traffic, an adapter must authenticate callbacks,
atomically deduplicate them, and persist the returned count in trusted,
workspace-scoped call-session state. Do not accept attempt counts from callers
or reset them on each callback. Transport errors are not collection attempts.

### Whole-call deadline admission

Per-step retries do not bound the total time spent across speech, confirmation,
and forwarding. `resolve_call_budget` checks one fixed deadline shared by those
steps without reading a clock or contacting a service:

```python
from zentomic.budget import resolve_call_budget

# Synthetic millisecond timestamps in the same clock domain.
# A future adapter persists the deadline once when the call session starts.
decision = resolve_call_budget(deadline_ms=601_000, now_ms=501_000)
assert (decision.action, decision.remaining_ms) == ("continue", 100_000)
assert resolve_call_budget(deadline_ms=601_000, now_ms=601_000).action == "hangup"
```

At or after the deadline, the immutable result is `hangup` with zero remaining
milliseconds, never a human fallback that could prolong the session. Both inputs
must be nonnegative integers; booleans, floats, and strings are rejected. There
is no default duration or product-plan policy. Use a trusted current clock and
a deadline from authorized session state, never caller/model fields. Do not
reset the deadline on retries, step transitions, or fallback.

For a step that needs a minimum amount of time, supply a trusted
`minimum_remaining_ms` threshold, including any safety margin:

```python
from zentomic.budget import resolve_call_budget

decision = resolve_call_budget(
    deadline_ms=601_000, now_ms=598_000, minimum_remaining_ms=5_000,
)
assert (decision.action, decision.remaining_ms) == ("hangup", 3_000)
```

The threshold must be a positive integer, not a boolean, float, or request
field. Exactly enough time permits `continue`; less time selects `hangup`
even before expiry. The default of 1 millisecond preserves deadline-only
admission. `remaining_ms` always reports actual time left, so adapters must
check `action`, not just whether the remaining time is positive. This does not
reserve or deduct time, guarantee completion, or enforce an operation timeout.

A future adapter must check before admitting each operation and persist a
terminal outcome before returning `render_hangup()`. This is only admission:
it does not stop an active Gather, Dial, or model request, schedule a timer,
enforce a billing cap, or prevent replay. Operation-specific timeouts still
need to account for the remaining budget. Clock rollback can extend admission;
clock consistency and durable terminal-state handling remain adapter concerns.

For operations accepting a millisecond timeout, `resolve_operation_timeout`
caps the configured maximum against this same deadline, leaving an optional
cleanup/transport margin:

```python
from zentomic.budget import resolve_operation_timeout

timeout_ms = resolve_operation_timeout(
    deadline_ms=601_000, now_ms=598_000,
    maximum_ms=5_000, minimum_ms=1_000, reserve_ms=500,
)
assert timeout_ms == 2_500
```

It returns `None` when the remaining time minus the reserve is below the
minimum, including at expiry. Do not start the operation in that case; follow
the terminal path. The minimum and maximum must be positive integer
milliseconds with minimum <= maximum; the reserve must be a nonnegative
integer. Booleans are rejected. Defaults are a 1 ms minimum and no reserve.
Invalid limits raise `ValueError` even after expiry. Exact integer arithmetic
is used without rounding up or resetting the original deadline.

For an operation accepting only whole seconds, set `granularity_ms=1000`:

```python
from zentomic.budget import resolve_operation_timeout

timeout_ms = resolve_operation_timeout(
    deadline_ms=601_000, now_ms=598_000,
    maximum_ms=5_000, minimum_ms=1_000, reserve_ms=500,
    granularity_ms=1_000,
)
assert timeout_ms == 2_000
timeout_seconds = timeout_ms // 1_000  # Only convert after checking for None.
```

The positive-integer granularity defaults to 1 ms, preserving existing behavior.
The helper rounds down after applying both the maximum and reserve, then checks
the minimum again. It returns `None`, never zero, if no usable multiple fits,
even when unrounded time met the minimum. Limits need not be exact multiples.
The result remains milliseconds; granularity does not change the return unit.

For work that must also finish within the current serverless invocation, pass
`invocation_remaining_ms` from a fresh, trusted runtime remaining-time reading:

```python
from zentomic.budget import resolve_operation_timeout

timeout_ms = resolve_operation_timeout(
    deadline_ms=601_000, now_ms=598_000,
    maximum_ms=5_000, minimum_ms=1_000, reserve_ms=500,
    invocation_remaining_ms=2_000,  # Synthetic remaining duration, not a timestamp.
)
assert timeout_ms == 1_500
```

The smaller of call time and invocation time is used before deducting the
reserve, applying the operation maximum, and rounding down. The reserve is
deducted once, leaving that margin within both budgets. The optional value must
be a nonnegative integer; zero admits no work, and `None` (the default) leaves
existing behavior unchanged. Invalid values raise `ValueError` even after the
call expires. Refresh this reading before each operation or retry, never use
the invocation's original timeout or a caller field. A new invocation's larger
budget cannot extend the persisted call deadline. `None` means do not start the
operation, not that the runtime has enough time left to persist or send a
terminal response. This adds no runtime integration or cancellation mechanism.

For a Lambda handler, `resolve_lambda_operation_timeout` supplies that runtime
bound directly from the trusted handler `context` using AWS's
[`get_remaining_time_in_millis()` method](https://docs.aws.amazon.com/lambda/latest/dg/python-context.html).
It samples the method once per decision and reuses the same call-deadline,
reserve, maximum, minimum, and granularity policy. This local example needs no
AWS SDK or credentials:

```python
from zentomic.lambda_budget import resolve_lambda_operation_timeout

class SyntheticContext:
    def get_remaining_time_in_millis(self):
        return 2_000

timeout_ms = resolve_lambda_operation_timeout(
    context=SyntheticContext(),
    deadline_ms=601_000, now_ms=598_000,
    maximum_ms=5_000, minimum_ms=1_000, reserve_ms=500,
)
assert timeout_ms == 1_500
```

Use the real handler context in an adapter, never a request field. Missing or
unreadable runtime time, non-integer values (including booleans), negative time,
and `None` raise `ValueError` rather than silently reverting to call-only limits.
Runtime exceptions produce a stable diagnostic without context details. Zero
remaining time returns `None`, meaning skip the operation. Call the helper again
before each operation or retry and provide a fresh trusted `now_ms`; it does
not read a wall clock or cache invocation time. No other context properties are
read, and a new invocation cannot extend the persisted call deadline.

For repeated operation admission within one invocation, bind the fixed policy
and trusted clock once with `make_lambda_operation_timeout_resolver`. It checks
configuration without reading either clock, then samples both for each decision:

```python
from zentomic.lambda_budget import make_lambda_operation_timeout_resolver

class SyntheticContext:
    remaining_ms = 2_000
    current_ms = 7_000

    def get_remaining_time_in_millis(self):
        return self.remaining_ms

context = SyntheticContext()
resolve_timeout = make_lambda_operation_timeout_resolver(
    context=context, deadline_ms=10_000, now_ms=lambda: context.current_ms,
    maximum_ms=5_000, minimum_ms=1_000, reserve_ms=500,
)
assert resolve_timeout() == 1_500  # First operation admission.
context.remaining_ms, context.current_ms = 1_499, 8_000
assert resolve_timeout() is None  # Skip the next operation or retry.
```

The bound resolver rejects clock rollback and increasing runtime readings
independently, so one clock cannot conceal a reset in the other. Equal readings
are allowed. Build a new resolver for each invocation, retaining the persisted
call deadline. This history is local, not persisted call state. It checks first
attempts as well as retries but does not wait, check terminal status, or enforce
dependency timeouts. `None` means skip work; clock failures raise safe
`ValueError` diagnostics. The single-decision helper remains unchanged.

For the DynamoDB stores' `before_request` boundary, use
`make_lambda_request_admission_hook` when the client has a separately enforced,
fixed request-time envelope. Its `required_request_ms` must cover that complete
envelope, including SDK retries. It requires that duration **plus** the cleanup
reserve to fit both budgets; it never admits a shorter partial request:

```python
from zentomic.lambda_budget import (
    RequestBudgetExhaustedError, make_lambda_request_admission_hook,
)

class SyntheticContext:
    remaining_ms = 1_500

    def get_remaining_time_in_millis(self):
        return self.remaining_ms

context = SyntheticContext()
before_request = make_lambda_request_admission_hook(
    context=context, deadline_ms=10_000, now_ms=lambda: 7_000,
    required_request_ms=1_000, reserve_ms=500,
)
assert before_request() is None  # Exact request-plus-reserve boundary fits.
context.remaining_ms = 1_499
try:
    before_request()
except RequestBudgetExhaustedError:
    pass  # Do not issue the request.
else:
    raise AssertionError("exhausted request budget must deny admission")
```

Pass this hook as `before_request` to either `DynamoDBCallStatusStore` or
`DynamoDBCallbackClaimStore`. Those stores ignore hook return values, so passing
a timeout resolver directly would **not** deny work when it returns `None`.
This hook raises `RequestBudgetExhaustedError` (a `TimeoutError`) for insufficient
time; malformed/unavailable clocks still raise safe `ValueError` diagnostics.
It shares the resolver's fresh-clock and reset checks. Construct a new hook per
invocation, retaining the persisted call deadline. No client timeout or retry
settings are changed, no request is cancelled, and no time is durably reserved.
Run `python -m tests tests.test_lambda_request_admission` for synthetic hook and
store-composition coverage, not live Lambda/SDK integration validation.

When using a timeout resolver, the adapter must apply its result, recheck on
retries, and include any delay before execution in its margin. This pure helper neither
cancels work nor guarantees cleanup fits in the reserve. Convert units without
rounding up; if a provider's minimum or granularity cannot fit, skip the work.
It is not a direct Gather/Dial wall-clock guarantee: those verbs have separate
timing semantics. No SDK integration, timer, or active cancellation is added.

### Offline TwiML collection renderer

`render_dtmf_gather` serializes a single hosted menu response without contacting
Twilio or exposing an endpoint:

```python
from zentomic.twiml import render_dtmf_gather

xml = render_dtmf_gather(
    "Press 1 for sales. Press 0 for reception.",
    action_path="/voice/menu-result",
)
```

The generated `Gather` collects one keypad character, uses POST, and requests a
callback even on silence (`actionOnEmptyResult="true"`). No finish key is used,
so `*` and `#` reach the resolver and can be configured as routes or the hangup
symbol. These attributes follow
the [Twilio Gather reference](https://www.twilio.com/docs/voice/twiml/gather).
Prompt markup is escaped as text, and invalid XML characters are rejected.
Project limits are 1000 prompt characters and a 1–60 second timeout (default 5).
All Say prompt renderers reject oversized text before whitespace or XML-character
scanning. The limit counts input characters, not UTF-8 bytes or trimmed text;
accepted prompts retain their whitespace unchanged.
Collection and farewell prompts preserve their original text through XML
parsing, including CR and CRLF line endings. Carriage returns are serialized as
character references to avoid [XML end-of-line normalization](https://www.w3.org/TR/xml/#sec-line-ends).
Literal reference text remains escaped text, and the character limit applies
before serialization. This preserves text, not a provider's spoken formatting.

Callback paths must contain slash-separated letters, ASCII digits, underscores,
or hyphens, starting with `/`. External URLs, queries, fragments, dot segments,
and percent escapes are intentionally unsupported. Use trusted configuration,
not caller/model input. This renderer is for hosted webhook responses only;
inline TwiML in the Calls API requires absolute callback URLs and is unsupported.

The example path is not implemented. A future adapter must authenticate the
callback, deduplicate it, and pass its input plus trusted attempt state to
`resolve_gather`. Render another menu only for `retry` (or initial collection),
never for `route` or `fallback`. Return XML with `Content-Type: application/xml`.
Serialization alone does not enforce retry budgets, authorize targets, or dial.

`render_hangup` provides a separate terminal response for a future explicit
end-call flow, with an optional farewell:

```python
from zentomic.twiml import render_hangup

xml = render_hangup("Thank you for calling. Goodbye.")
# <Response><Say>Thank you for calling. Goodbye.</Say><Hangup /></Response>
```

Omit the prompt (or pass `None`) for only `Hangup`. Supplied text uses the same
nonblank, 1000-character and XML-safety limits as collection prompts. The
attribute-free `Hangup` is always the final top-level verb, following the
[Twilio Hangup reference](https://www.twilio.com/docs/voice/twiml/hangup).
Unlike `Reject`, `Hangup` does not prevent answering a call or provider billing.
Rendering remains fully offline. This does not change routing: `fallback`
still selects its configured target, and no digit implicitly ends a call.
Only an explicitly configured `resolve_gather(..., hangup_digit=...)` opts
into the separate terminal decision described above.
A future authenticated adapter must decide when termination is appropriate;
the renderer neither verifies caller intent nor changes persisted session state.

For an authorized inbound call that must be declined before answer, use
`render_reject`. It always emits `Reject` as the only verb:

```python
from zentomic.twiml import render_reject

xml = render_reject(reason="busy")
# <Response><Reject reason="busy" /></Response>
```

The default `reason="rejected"` omits the optional attribute and requests the
provider's standard not-in-service response; `busy` requests a busy signal.
These are the only accepted values. Twilio documents that `Reject` must be the
first verb to avoid answering the call, and that later verbs are unreachable,
so the renderer cannot include a greeting or farewell. It is intended for a
future authenticated, workspace-authorized spam or policy decision, not direct
caller/model input. Rendering is offline and does not classify a caller, block
a number, change persisted state, expose an endpoint, or place/reject a call.
See the [Twilio Reject reference](https://www.twilio.com/docs/voice/twiml/reject).

### Offline voicemail recording renderer

`render_voicemail` serializes a trusted consent prompt followed by one bounded
`Record` verb. It requires separate hosted callbacks for continuing call flow
and for learning when the recording is available or absent:

```python
from zentomic.twiml import render_voicemail

xml = render_voicemail(
    "Please leave a message after the beep. By continuing, you consent to recording.",
    action_path="/voice/voicemail-result",
    recording_status_path="/voice/voicemail-status",
    max_length=120,
)
```

Both callbacks use POST and the same root-relative path restrictions as Gather.
The status callback subscribes to `completed` and `absent`; use it instead of
assuming the action callback means audio is already available. The renderer
always enables the beep, trims surrounding silence, and accepts one DTMF finish
key. `max_length` is project-limited to integer values from 2 through 600
seconds, and the silence `timeout` to 1 through 60 seconds. Transcription is not
requested, avoiding an implicit paid processing feature. These attributes
follow the [Twilio Record reference](https://www.twilio.com/docs/voice/twiml/record).

Recording has privacy, consent, retention, access-control, and payment-data
implications. The prompt is trusted configuration, but this helper cannot prove
that it satisfies the laws applying to a caller. A live adapter must authenticate
and bind both callbacks, deduplicate them, authorize the current voicemail step,
store only provider identifiers needed by policy, and restrict retrieval and
retention. Never log recording URLs or caller audio. The helper performs no
recording, storage, download, transcription, endpoint, or provider request.

`resolve_voicemail_result_event` adds an authenticated Record `action` callback
boundary. It binds the request to the trusted account and call, admits only a
canonical duration within the configured `max_length`, and recognizes only the
configured finish key, provider `hangup`, or missing/blank `Digits`:

```python
# example: compile-only
from zentomic.voicemail_event import resolve_voicemail_result_event

decision = resolve_voicemail_result_event(
    event,
    public_url=configured_voicemail_result_url,
    validator=trusted_request_validator.validate,
    expected_account_sid=session_account_sid,
    expected_call_sid=session_call_sid,
    max_length=120,
    finish_on_key="#",
)
```

The result contains only `action`, `duration_seconds`, and `ended_by`; the
callback's recording URL, audio, and unrelated fields are neither accepted nor
returned. `hangup` remains terminal, while a finish key or silence/length stop
can continue call flow. The action duration is preliminary and does not prove
that audio is available. Use the separately authenticated recording-status
callback for availability and final post-trim duration.

`resolve_claimed_voicemail_result_event` also claims one trusted voicemail step
after authentication and result admission but before returning the decision.
Malformed or rejected callbacks cannot consume the step, and exact replays fail
closed. Production requires a durable, workspace-authorized current-step claim
and an independent deduplication lifecycle for the status callback. Neither
helper fetches recordings, persists data, renders TwiML, or performs I/O.

`resolve_voicemail_recording_status_event` provides that separate authenticated
status boundary. It accepts only a `RecordVerb` source, one channel, a Twilio
`RE` recording identifier, and documented `completed`, `absent`, or `failed`
status. Completed callbacks require a canonical duration within the trusted
`max_length`; unavailable callbacks may omit it. The returned value exposes
only availability, the recording identifier, and the final duration for
available media. It never returns `RecordingUrl` or caller audio. An absent or
failed recording is unavailable even if the callback includes a duration.

```python
# example: compile-only
from zentomic.voicemail_status_event import (
    resolve_voicemail_recording_status_event,
)

status = resolve_voicemail_recording_status_event(
    event,
    public_url=configured_voicemail_status_url,
    validator=trusted_request_validator.validate,
    expected_account_sid=session_account_sid,
    expected_call_sid=session_call_sid,
    expected_recording_sid=session_recording_sid,
    max_length=120,
)
```

`resolve_claimed_voicemail_recording_status_event` additionally deduplicates a
trusted status step after admission. Its `status_step_id` must be distinct from
the Record action callback step. When trusted session state already contains the
provider recording identifier, pass `expected_recording_sid` to either helper so
a status for another recording cannot be admitted or consume the claim. Invalid
trusted identifiers fail before authentication; a valid mismatch fails before
claiming. Production must durably authorize that step and apply storage,
retention, and access policy outside these offline helpers.

`InMemoryVoicemailStatusStore` is a process-local adapter test double for the
sanitized final result. It keys observations by exact workspace, call, and
recording identifiers. The first final observation wins, exact redelivery is
idempotent, and contradictory redelivery fails without overwriting stored
metadata. It stores neither a recording URL nor audio. The configured capacity
is only a local test bound: production still needs durable workspace-authorized
storage, retention/expiry policy, encryption, and idempotent downstream effects.

`record_voicemail_recording_status_event` composes that boundary with callback
authentication, trusted account/call/recording binding, and status admission.
It validates the exact trusted storage key and adapter shape before authenticating,
never lets signed callback fields choose the key, and verifies that the adapter
returns the admitted immutable result. Invalid callbacks never reach storage.
The helper does not retrieve media, acknowledge callbacks, or perform provider I/O.

After application authentication and workspace authorization,
`load_voicemail_recording_status` provides the matching read boundary. It
validates the adapter and trusted workspace/call/recording key before loading,
preserves a missing result as `None`, and rejects malformed or cross-recording
adapter values. It does not authorize a caller or expose recording media:

```python
# example: compile-only
from zentomic.voicemail_status_store import load_voicemail_recording_status

status = load_voicemail_recording_status(
    authorized_workspace_id,
    session_call_sid,
    session_recording_sid,
    store=trusted_voicemail_status_store,
)
```

After a separately authorized retention workflow deletes the provider media,
`delete_voicemail_recording_status` can conditionally remove its sanitized
metadata. It requires the exact previously loaded immutable status, rejects a
stale value without deleting the current observation, and treats an already
missing value as an idempotent result. The helper validates the adapter result
but does not delete media, authorize the workspace, or contact a provider.
Production must use a durable tombstone or equivalent transaction so a late
recording-status callback cannot recreate metadata after retention cleanup.

For adapters that support that stronger boundary,
`expire_voicemail_recording_status` conditionally replaces the exact expected
status with a tombstone. The included local store then rejects late redelivery
for that recording key. Tombstones count toward its configured capacity because
dropping one would remove the recreation guard. A production adapter must make
the replacement atomic and keep the tombstone for the required replay window;
the helper still does not delete provider media or authorize retention work.
When cleanup must retain the exact tombstone version for a later purge,
`expire_voicemail_recording_status_snapshot` performs the replacement and
returns its new versioned expiry snapshot in one adapter operation. Missing or
already expired state returns `None`, so an old retention worker cannot adopt a
newer recording lifecycle's tombstone through a follow-up read. Production
adapters must implement this as one conditional durable write and return.
`is_voicemail_recording_status_expired` provides a separate trusted-key lookup
that distinguishes a retained tombstone from never-recorded metadata without
revealing the deleted status. Its result is only an observation, not permission
to accept a callback or remove a tombstone; decisions that depend on expiry
state still require an atomic durable adapter operation.
When one reader needs to distinguish all three states without racing two adapter
lookups, `inspect_voicemail_recording_status` returns one validated atomic
snapshot containing active metadata, an expiry marker, or neither for missing
state. An expired snapshot includes a positive, adapter-issued version without
exposing deleted metadata. It never combines active and expired state. The
snapshot is still only an observation; use a conditional durable write for any
decision that must remain valid while storage changes.
After the provider replay window has elapsed, a separately authorized cleanup
can call `purge_voicemail_recording_status_expiry` to remove only the matching
tombstone and release adapter capacity. It requires the previously inspected
expiry snapshot so stale cleanup cannot remove a newer tombstone for the same
key. Missing or active state is left intact, while a version mismatch is a
conflict. Purging also releases the recreation guard, so a production adapter
must verify its durable retention deadline atomically and must not use this
helper as a clock, authorization, or provider-media operation.
Cleanup workers that need an atomic deletion receipt can instead call
`purge_voicemail_recording_status_expiry_snapshot`. Its adapter operation
returns only the exact tombstone it removed, or `None` for missing or active
state, so the worker does not need a racy read after releasing the recreation
guard. The receipt must match the expected version; the same authorization,
deadline, and provider-media boundaries still apply.
For adapters that persist the replay-window deadline with the tombstone,
`expire_voicemail_recording_status_snapshot` accepts `purge_after_ms` and returns
a versioned snapshot carrying that exact trusted timestamp. Later,
`purge_due_voicemail_recording_status_expiry` requires the same version and
deadline, supplies a fresh trusted `now_ms`, and accepts only the exact removed
tombstone as its receipt. The adapter must compare the durable values and the
deadline in one conditional delete. A not-yet-due tombstone is left intact, and
an obviously early trusted timestamp is rejected before calling the adapter.
The adapter must still enforce the persisted deadline atomically because its
durable state can differ from the worker's previously observed snapshot. The
legacy purge helpers reject scheduled tombstones so they cannot bypass that
check. These helpers do not read a clock, choose a retention period, authorize
cleanup, or delete provider media.
If a provider replay window or retention hold grows after scheduling,
`extend_voicemail_recording_status_expiry_deadline` conditionally moves the
exact tombstone's deadline later and returns the updated snapshot in the same
adapter operation. It compares both the version and prior deadline, so stale
cleanup cannot overwrite a newer schedule. Equal or earlier deadlines are
rejected before the adapter call; the boundary deliberately cannot shorten an
established recreation guard. The adapter must persist the comparison and
update atomically. The local adapter also proves that concurrent extension
workers cannot overwrite each other's chosen deadline: exactly one conditional
update wins and the other observes a conflict. The helper does not choose
policy, read a clock, or authorize the extension.
To apply a retention hold that cancels scheduled cleanup,
`unschedule_voicemail_recording_status_expiry_deadline` conditionally removes
the exact tombstone's deadline while preserving its version and recreation
guard. A stale due-purge worker then conflicts instead of deleting the
tombstone. The included local adapter exercises the same race under one lock,
so a due purge and a retention hold cannot both succeed. It also proves that
concurrent workers applying the same hold issue exactly one transition receipt;
the stale worker conflicts and the unscheduled tombstone remains intact. A
deadline extension racing the hold is likewise atomic: exactly one transition
wins, leaving either the extended schedule or the unscheduled tombstone, never
a partially applied combination. The hold does not make the tombstone
permanently unpurgeable:
releasing it requires a fresh unscheduled snapshot. To restore timed cleanup
without briefly releasing the recreation guard,
`schedule_voicemail_recording_status_expiry_deadline` conditionally adds a new
trusted deadline to that exact version and returns the updated tombstone
atomically. The hold may instead be released through the separately authorized
unscheduled-purge boundary when immediate removal is the intended policy. The
unscheduling adapter must compare the version and prior deadline in one write;
the scheduling adapter must likewise compare the version and absence of a
deadline. The local adapter also proves that concurrent hold-release workers
cannot overwrite each other's chosen deadline: exactly one conditional update
wins and the other observes a conflict. Scheduling a released hold also races
safely with an authorized immediate purge: only one transition succeeds, so
the tombstone is either retained with its new deadline or removed completely,
never both scheduled and reported as purged. Neither helper chooses policy,
reads a clock, authorizes the transition, or contacts a provider.
Retention workers can discover cleanup work through
`list_due_voicemail_recording_status_expiries`. The adapter returns a bounded,
workspace-scoped tuple containing only scheduled tombstones due by the trusted
`now_ms`, ordered by deadline and opaque identifiers for deterministic paging.
Every result carries the exact immutable snapshot required by the conditional
due-purge boundary. Discovery is only an observation: an extension, hold, or
newer lifecycle between listing and deletion causes the later conditional purge
to conflict or no-op instead of deleting changed state. The helper validates
the bound, ordering, uniqueness, identifiers, and snapshots, but does not read
a clock, authorize cleanup, mutate storage, or contact a provider.

### Offline speech collection renderer

`render_speech_gather` prepares a speech-only collection (US English by default) for a future
intent classifier, without starting a call or contacting a provider:

```python
from zentomic.twiml import render_speech_gather

xml = render_speech_gather(
    "How can we help you today?",
    action_path="/voice/speech-result",
    timeout=5,
    speech_timeout=2,
)
```

By default the XML uses `input="speech"`, `language="en-US"`, POST, and
`actionOnEmptyResult="true"`. `timeout` controls waiting for input;
`speech_timeout` controls the pause ending an utterance. Neither is a
whole-call duration or billing cap. These attributes follow the
[Twilio Gather reference](https://www.twilio.com/docs/voice/twiml/gather).
`timeout` is project-limited to integers from 1 through 60 seconds.
`speech_timeout` accepts the same integer range or exact lowercase `"auto"`,
which stops recognition at the first pause; booleans and other strings remain
invalid. Prompt and callback-path validation are identical to the keypad
renderer. No speech model or partial transcription callback is selected by default;
keypad collection remains unchanged.

Optional `language` selects an explicit recognition locale from the project's
small starter allowlist: `en-US`, `en-GB`, `en-IN`, `es-US`, `es-ES`, or `hi-IN`.
For example, preview Indian English recognition while keeping an English prompt:

```python
from zentomic.twiml import render_speech_gather

xml = render_speech_gather(
    "Say sales or support.", action_path="/voice/speech-result",
    language="en-IN", hints=["sales", "support"],
)
```

Tags must match exactly; invalid values raise a privacy-safe `ValueError` before
vocabulary is consumed, with no locale inference or fallback. Omitting the
argument or supplying `en-US` preserves previous XML byte for byte. This sets
only Gather recognition, not the nested Say language/voice, prompt translation,
classifier behavior, or confirmation language. It is not automatic multilingual
recognition. The allowlist is a project policy, not Twilio's complete language
catalog or a compatibility guarantee. Verify the account region, speech model,
language, hints, and separately configured prompt voice against the current
[Twilio language/model reference](https://www.twilio.com/docs/voice/twiml/gather#language)
before live use. No live recognition is tested here. The offline demo defaults
to US English and can preview these explicit locales; no production endpoint or
workspace setting is added.

Optional `speech_model` selects one stable generic provider model from the
project allowlist:

```python
from zentomic.twiml import render_speech_gather

xml = render_speech_gather(
    "Say sales or support.", action_path="/voice/speech-result",
    speech_model="phone_call",
)
```

Accepted names are exact lowercase `default`, `numbers_and_commands`, and
`phone_call`. `None` omits `speechModel`, preserving prior XML and provider
selection. Invalid values fail before optional vocabulary is consumed. The
allowlist deliberately excludes experimental and provider-specific names; it
does not guarantee that every allowed model works with every language, region,
hint, or profanity setting. Verify the complete configuration before live use.

Optional `profanity_filter` explicitly serializes Twilio's recognition-output
redaction preference:

```python
from zentomic.twiml import render_speech_gather

xml = render_speech_gather(
    "Say sales or support.", action_path="/voice/speech-result",
    profanity_filter=False,
)
```

Only exact booleans are accepted. `True` and `False` render
`profanityFilter="true"` and `profanityFilter="false"`; `None` omits the
attribute and preserves prior XML byte for byte. Validation happens before
optional vocabulary is consumed. This flag does not inspect text, filter local
fixtures, or guarantee that a chosen recognition language/model supports the
setting. Twilio documents unsupported combinations, so validate the complete
provider configuration before deployment.

Optional `hints` provide trusted business vocabulary for recognition:

```python
from zentomic.twiml import render_speech_gather

xml = render_speech_gather(
    "Say sales, support, or billing.", action_path="/voice/speech-result",
    hints=["sales", "technical support", "billing"],
)
```

The list or tuple is snapshotted once, preserving phrase order and duplicates.
`None` and empty collections omit the attribute, preserving existing XML.
Following [Twilio's hints limits](https://www.twilio.com/docs/voice/twiml/gather#hints),
at most 500 phrases of 100 Unicode characters each are accepted. Entries must
be nonblank XML text; this project also rejects commas, ASCII control
characters, and Unicode next-line (U+0085), line-separator (U+2028), and
paragraph-separator (U+2029) characters to keep each entry on one line.
Inline Unicode spaces, such as nonbreaking spaces, are preserved. Text is
escaped, not normalized. Never put secrets, transcripts, or personal/customer
data in hints: executing the XML would disclose them to the speech provider. Hint and
class-token support depends on the selected provider/model; rendering does not
check compatibility, promise recognition accuracy, classify intent, or bypass
confirmation. The offline speech demo can preview hints using `--speech-hint`;
default demo output and endpoints are unchanged.

The example endpoint is not implemented. A future adapter must authenticate
and bind callbacks to the current call step, deduplicate them, and handle
missing speech with a persisted retry budget. Treat `SpeechResult` as
untrusted text, not a route identifier or evidence of caller confirmation.
Classification must produce an allowlisted pending intent and require explicit
confirmation before forwarding. This renderer does not implement that flow,
transcription, storage, consent handling, or production speech integration.
Generating XML is offline; executing speech collection with a provider is not.

### Bounded speech result admission

`resolve_speech_gather` applies a finite collection budget before a future
classifier receives text. It does not call a model or select an intent:

```python
from zentomic.speech import resolve_speech_gather

decision = resolve_speech_gather(
    "I need billing help", fallback_target="reception", attempts=0,
)
assert (decision.action, decision.transcript, decision.attempts) == (
    "classify", "I need billing help", 1,
)
assert decision.target is None
```

Supply `SpeechResult` only after authenticating and binding the callback to
the current speech step. Missing, non-string, blank, oversized, or invalid
Unicode text retries within the budget, then falls back to the configured
human target. The fixed ceilings are `MAX_TRANSCRIPT_CHARS` at 2000 Unicode
characters, `MAX_TRANSCRIPT_UTF8_BYTES` at 8000 bytes, and
`MAX_TRANSCRIPT_WORDS` at 1000 whitespace-delimited words. The compatibility
default for `MAX_TRANSCRIPT_LINES` is 2000. Trusted workspace
policy may lower `max_transcript_characters`, `max_transcript_utf8_bytes`, or
`max_transcript_words`, or may set line bounds, to keep future
classifier inputs smaller. It may also
raise `min_transcript_characters`, `min_transcript_utf8_bytes`, or
`min_transcript_words` from their defaults of 1 to avoid classifier work for
noise-like short results. `min_transcript_lines` can likewise require structured
multiline input when a trusted workflow expects it. Minimum characters and bytes are counted after
trimming surrounding Unicode whitespace. Each minimum cannot exceed its
matching maximum policy. Minimum characters must fit under the byte ceiling,
and a minimum of N whitespace-delimited words requires room for at least
`2N - 1` characters and UTF-8 bytes. The byte minimum must be reachable within
the character ceiling after those separators are reserved. Impossible
combinations fail before authentication or collection attempts are consumed.
Maximum character and byte limits include surrounding whitespace; the byte
limit is measured after strict UTF-8 encoding. Words are nonempty segments
separated by Unicode whitespace, so this is not a linguistic segmenter or
model-token limit. Lines use Python's Unicode line-boundary rules. Required word
and line separators can share whitespace, but their combined minimum must fit
within the character and byte ceilings. Limiting lines can reject unexpected
multiline provider output before prompt construction but is not
prompt-injection protection.
Setting `require_transcript_alphanumeric=True` also rejects otherwise bounded
text that contains no Unicode letter or number. This opt-in noise filter admits
letters and numbers across scripts, preserves accepted text unchanged, and is
not language detection, intent validation, or prompt-injection protection.
Setting `require_transcript_letter=True` additionally rejects numeric-only text
while admitting alphabetic characters across scripts. Callback fields cannot
enable or disable these trusted workspace policies. Setting
`require_transcript_printable=True` rejects any non-printable code point across
the complete original transcript, including surrounding whitespace. Because
Python-recognized line boundaries are non-printable, that option cannot be
combined with `min_transcript_lines` greater than 1. Invalid combinations fail
before authentication or collection attempts are consumed.
Surrogate code points in Python strings are rejected without replacement or
normalization, so admitted text can be encoded for a classifier dependency.
The form decoder already rejects malformed UTF-8; this also protects direct
uses of the speech policy outside that transport decoder.
Speech and confidence values must be exact built-in strings. Programmatic
string subclasses are treated as malformed before their hooks can run.
An optional trusted `minimum_confidence_percent` integer from 0 through 100 can
gate an explicitly supplied provider `Confidence` score. A present score must
be a bounded decimal from 0 through 1; a lower or malformed score follows the
same retry/fallback policy and is never reflected in the decision. Missing
confidence remains admissible because Twilio does not guarantee that field is
present or accurate. Set trusted `require_confidence=True` to make an omitted
score follow the same retry/fallback budget; present scores must then be valid
even without a threshold. Treat either policy as a routing quality hint, not proof
of caller intent, identity, or authorization. See Twilio's
[Gather action parameters](https://www.twilio.com/docs/voice/twiml/gather#action).
Every completed collection consumes one attempt. Valid text on the last
attempt can still be classified; an already exhausted budget always falls
back without incrementing. Counts and fallback configuration follow
`resolve_gather` validation. Retry/fallback decisions contain no transcript.

`SpeechDecision` omits its transcript from `repr` and `str`, including when a
decision appears inside a list or dictionary, to reduce accidental disclosure
in diagnostics. The original text remains available through `.transcript` for
classification and still participates in equality. This is not general-purpose
redaction: explicit attribute logging, `dataclasses.asdict`, and other object
serialization can still expose caller text. Do not log or persist those without
appropriate privacy controls.

`classify` is permission to proceed to a separately configured classifier,
not confirmation or authorization to dial. Text remains untrusted, including
instructions embedded in speech. Classifier output must still pass the
allowlisted intent and caller-confirmation policies. A future adapter must
atomically deduplicate and persist the decision before model calls or retries;
never take the attempt count from callback fields or reset it on each request.
This helper neither persists state nor enforces model costs or whole-call limits.

### Strict classifier response boundary

`parse_intent_response` admits a pending intent from a future classifier's text
response. The application contract is one JSON object with exactly one field:

```python
from zentomic.classification import parse_intent_response

pending = parse_intent_response(
    '{"intent":"sales"}', allowed_intents=("sales", "support"),
)
assert pending == "sales"
```

Labels match the trusted workspace allowlist exactly, without trimming or case
folding. Invalid output returns `None`: unknown/non-string labels, duplicate
JSON keys (including escaped duplicates), extra fields, Markdown wrappers,
malformed JSON, and responses over 4096 UTF-8 bytes including whitespace.
Model-supplied destinations, confirmation flags, and retry counts are never
accepted. Invalid allowlist configuration raises `ValueError`; an empty
allowlist admits nothing. Allowlist labels must be nonblank UTF-8 strings of at
most 256 bytes, even when the response is missing or invalid. Clearly oversized
labels are rejected before whitespace scanning or encoding; multibyte labels are
checked by encoded length. Surrogate code points in configuration are rejected
with a generic error before parsing, so an escaped JSON string cannot admit a
non-encodable pending label. Valid Unicode labels and JSON surrogate pairs
representing real Unicode characters remain supported; labels are never
normalized, repaired, or case-folded. Oversized or otherwise invalid output
labels fall back without allowlist lookup. This check applies to classifier
admission and confirmed-intent routing labels, not all routing identifiers.
The parser does not log output or call a provider.

A future adapter must handle `None` with a bounded retry or human fallback,
persist accepted labels as pending within the authenticated current call step,
and use the separate caller-confirmation policy before routing. Acceptance is
not proof of classification accuracy, prompt-injection resistance, caller
confirmation, or workspace authorization. This adds no model/SDK integration,
provider response-envelope handling, endpoint, persistence, or token-cost cap.

### Hosted voice-step transitions

`resolve_transition_budget` bounds rapid step changes even when the whole-call
deadline has not expired. Pass the previously admitted transition count from
trusted call-session state and an explicit configured maximum:

```python
from zentomic.budget import resolve_transition_budget

decision = resolve_transition_budget(transitions=2, max_transitions=3)
assert (decision.action, decision.transitions) == ("continue", 3)
decision = resolve_transition_budget(transitions=decision.transitions, max_transitions=3)
assert (decision.action, decision.transitions) == ("hangup", 3)
```

Each `continue` admits exactly one next step, including the last allowed one.
At or above the limit, `hangup` preserves the count; a zero limit admits no
transitions. Both counts must be nonnegative integers, never booleans or caller
input. Authenticate, bind, and deduplicate callbacks first. Atomically persist
the new count and authorized next step before acting. Keep one counter across
menus, confirmation, and fallback; do not reset it on redirects or new Lambda
invocations. Replays and concurrent writes require a storage-level guard, which
this helper does not implement. Continue enforcing whole-call deadlines and
per-step retry budgets independently. On `hangup`, emit `render_hangup()` rather
than redirecting or dialing. Tests simulate a rapid redirect loop offline;
no live endpoint, persistence, or provider integration is added.

To apply both whole-call limits with one decision, use `resolve_voice_step_budget`:

```python
from zentomic.budget import resolve_voice_step_budget

decision = resolve_voice_step_budget(
    deadline_ms=100, now_ms=95, minimum_remaining_ms=10,
    transitions=1, max_transitions=3,
)
assert (decision.action, decision.remaining_ms, decision.transitions) == ("hangup", 5, 1)
```

Both the fixed deadline and transition limit must admit the next step. Only a
combined `continue` increments the count; denial preserves it, even if the count
alone would have admitted work. `remaining_ms` reports actual time left, not a
reservation or permission to continue. Both policies validate their inputs even
if one denies work. The minimum time defaults to 1 ms. Existing individual
helpers remain available and unchanged.

Pass optional `call_status` from trusted stored parent/session state to also
deny new work after the call ends. All terminal statuses recognized by
`is_terminal_call_status` return `hangup` without spending a transition, while
still reporting actual time left and validating both budgets. Active statuses
do not bypass either budget. Unknown statuses raise `ValueError`; omitted or
`None` preserves budget-only behavior and is not proof that the call is active.
Never use a caller-supplied field or child-leg result as the session status.

```python
from zentomic.budget import resolve_voice_step_budget

decision = resolve_voice_step_budget(
    deadline_ms=100, now_ms=0, transitions=1, max_transitions=3,
    call_status="completed",
)
assert (decision.action, decision.remaining_ms, decision.transitions) == ("hangup", 100, 1)
```

This is a pure composition, not a session controller. Authenticate, bind to the
expected step, reject replays, and check persisted terminal state first. Save
the returned count atomically with the next step and a condition on the stored
session status before work; on a conflict, reload state and recompute with a
fresh clock. A budget denial on an active call still needs a durable terminal
decision. An already terminal call must not repeat cleanup or emit another
call operation merely because this helper returns `hangup`.
Per-step retries, operation/invocation timeouts, and active
cancellation remain separate. Offline tests cover both denial paths, exact
boundaries, all known call statuses, counter preservation, strict configuration,
and repeated decisions;
they do not test database concurrency or live calls.

`tests/test_voice_admission_flow.py` composes authentication, terminal-state
checks, combined admission, and proxy-wrapped redirects across synthetic v1/v2
callbacks. It verifies a shared counter across different voice steps, fresh
clock checks, caller-field isolation, and no admission after authentication
failure or a terminal decision. Its state is sequential and test-owned, not a
durable session implementation or a test of replay protection, atomic writes,
provider signature cryptography, or operation timeout enforcement.

`render_redirect` serializes a server-selected transition, for example from an
accepted pending intent to its confirmation step. It emits only a top-level
[`Redirect` with explicit POST](https://www.twilio.com/docs/voice/twiml/redirect),
not an HTTP 3xx response or a phone transfer:

```python
from zentomic.twiml import render_redirect
from zentomic.response import twiml_response

response = twiml_response(render_redirect(action_path="/voice/confirm-intent"))
assert response["statusCode"] == 200
assert response["body"] == (
    '<Response><Redirect method="POST">/voice/confirm-intent</Redirect></Response>'
)
```

Paths use the existing root-relative named-segment policy: no external hosts,
queries, fragments, traversal, or encoded separators. Use trusted application
configuration, never caller/model input. All four path-bearing renderers
(keypad Gather, speech Gather, Dial, and Redirect) enforce a 2048-character
inclusive limit (`MAX_ACTION_PATH_CHARACTERS` in `zentomic.twiml`) before path
matching or serialization. Accepted paths are ASCII, so this also caps their
UTF-8 byte length. Oversized paths raise a generic `ValueError`, without
echoing or truncating the path. This is a local application bound, not a
provider URL limit or a check that the callback route exists.

Persist the authorized next step before
responding; authenticate and bind the next callback to that stored step. Carry
forward the original deadline and bounded transition/retry counters. Rendering
does not prevent loops, reset counters, fetch a URL, or add an endpoint. These
paths require hosted TwiML with a base URL, not inline Calls API TwiML.

### TwiML proxy responses

`twiml_response` wraps an existing renderer's output in a success envelope for
API Gateway [REST v1 proxy integrations](https://docs.aws.amazon.com/apigateway/latest/developerguide/set-up-lambda-proxy-integrations.html)
and [HTTP v2 proxy integrations](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html).
It returns status 200, `Content-Type: application/xml; charset=utf-8`,
`Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, and
`isBase64Encoded: false`. The XML stays unchanged in `body`, not JSON-quoted or
base64-encoded. Return the dictionary from a future Lambda adapter; let the
runtime serialize the outer envelope.

The helper accepts at most 64 KiB of UTF-8 XML and rejects oversized output
before building the proxy envelope. The limit is inclusive and counts encoded
bytes, so accepted Unicode remains unchanged. This is a conservative local
application boundary, not a claim about API Gateway or Twilio response limits.

```python
from zentomic.response import twiml_response
from zentomic.twiml import render_hangup

response = twiml_response(render_hangup("Goodbye."))
assert response["statusCode"] == 200
assert response["body"] == "<Response><Say>Goodbye.</Say><Hangup /></Response>"
assert response["isBase64Encoded"] is False
```

Supply only application-generated TwiML after authenticating the callback,
authorizing the decision, and persisting required call state. This helper checks
only that the input is nonblank, UTF-8 encodable, and within the size limit, not
XML validity, allowed verbs, or destination safety. It does not sanitize
caller/model XML.
Authentication failures require a separate non-success response, not this
success-only wrapper. Headers are newly allocated per invocation; no request
headers are reflected. Offline tests cover every renderer, Unicode and XML
escaping, exact byte boundaries, early oversized rejection, JSON envelope round
trips, invalid text, and independent headers.
This adds no voice endpoint or live API Gateway/provider verification; the
existing `/health` handler remains unchanged.

### Offline forwarding renderer

`render_dial(numbers, action_path=..., timeout=20, time_limit=14400)` serializes one `Dial` with
1-10 unique `Number` children. Supply a list or tuple of already authorized,
workspace-resolved phone destinations, not the opaque identifiers returned by
the routing helpers. Values must have E.164-style syntax: `+`, a nonzero first
digit, and 2-15 ASCII digits total. No trimming or normalization is performed;
extensions, SIP addresses, duplicates, and malformed values raise `ValueError`.
Syntax validation does not establish number assignment, ownership, or permission.
The renderer snapshots no more than 11 entries before rejecting an oversized
or changing collection, so validation cannot allocate an unbounded destination
tuple or serialize more than the configured ten-number fan-out.

The renderer explicitly selects simultaneous ringing and disables Dial recording.
The first connected destination wins, which can include voicemail, as explained
in the [Twilio Number reference](https://www.twilio.com/docs/voice/twiml/number).
The required action uses POST and the same root-relative path restrictions as
the Gather renderer. A future action handler must authenticate and handle the
Dial outcome, including no-answer/busy/failure, before deciding what happens next.
The project accepts integer ringing timeouts of 5-60 seconds (default 20).
This is not a conversation-duration or billing cap; Twilio also adds a ringing
buffer. See the [Dial reference](https://www.twilio.com/docs/voice/twiml/dial).

Use `time_limit` to bound the connected duration of each Dial separately from
ringing. It emits Twilio's `timeLimit` attribute and accepts integers from 1 to
14400 seconds; booleans, floats, strings, and `None` are rejected. The default
explicitly preserves Twilio's standard four-hour limit. For example:

```python
from zentomic.twiml import render_dial

xml = render_dial(
    ["+12025550100"],  # Fictional fixture, not a real destination.
    action_path="/voice/dial-result", timeout=20, time_limit=600,
)
```

This requests a ten-minute connected limit for this forwarding step, following
the [Twilio timeLimit contract](https://www.twilio.com/docs/voice/twiml/dial#timelimit).
Longer account-specific limits are intentionally unsupported. Supply the limit
from trusted workspace policy, not caller/model input. It does not cap the
parent call, menu time, later fallback attempts, or charges. A future adapter
must track the remaining session budget across steps, terminate on exhaustion,
and handle the authenticated Dial action callback. Serialization alone does
not enforce a live limit or verify provider behavior.

This is XML serialization only: it does not send TwiML, expose a voice endpoint,
load numbers, or make calls. Use only trusted application configuration. A live
adapter must authorize each destination within the current workspace, enforce
dialing/cost policy, deduplicate callbacks, and manage call state. Never pass
caller/model-supplied phone numbers directly to this renderer. Output contains
destinations, so do not log it with real configuration. Hosted webhook responses
only; inline Calls API TwiML remains unsupported.

### Bounded forwarding outcomes

`resolve_dial_result` supplies an offline policy for the Number forwarding
renderer above:

```python
from zentomic.dial import resolve_dial_result

decision = resolve_dial_result(
    "no-answer", fallback_target="reception", fallback_used=False,
)
assert (decision.action, decision.target) == ("fallback", "reception")
```

Pass authenticated `DialCallStatus`, not the parent `CallStatus` or a Number
status-callback event. The supported values follow the
[Twilio Dial action contract](https://www.twilio.com/docs/voice/twiml/dial#dialcallstatus):
`busy`, `no-answer`, and `failed` select the configured fallback once;
`completed` and `canceled` select `hangup` with no target. This is Zentomic's
policy, not a provider-mandated next action. Once `fallback_used=True`, failures
also select `hangup`, preventing repeated forwarding through this policy.
Missing, malformed, unknown, and Conference-only `answered` statuses raise
`ValueError` without echoing input. Values are not normalized. The fallback
must be a nonblank opaque identifier and the state flag must be an actual
boolean, even for terminal outcomes. Decisions are immutable.

An adapter must authenticate and bind the callback to the current call and
expected dial step, authorize the fallback within that workspace, and atomically
deduplicate the callback and mark fallback as used **before** executing it.
Load this flag from trusted session state, never the callback; do not reset it
between attempts. These guarantees are not implemented by this pure helper.
Do not apply this Number-only policy to conferences or child status callbacks.
A `hangup` decision can use `render_hangup`; a `fallback` decision still needs
authorized target resolution. No endpoint, persistence, or real call is added.

### Authenticated keypad collection boundary

`zentomic.gather_event.resolve_gather_event` combines the existing form,
signature, account/call binding, and bounded keypad policies. Supply a trusted
workspace route mapping and session attempt count. Only authenticated `Digits`
is consumed; request fields cannot replace routes, attempt limits, fallback,
or the hangup key. Missing digits use the existing silence/retry behavior.
The route mapping is bounded to twelve entries and copied before invoking the
injected validator, so oversized configuration cannot trigger an unbounded
copy and changes to the original mapping during validation do not change this
decision.

The function returns a `GatherDecision`, not TwiML or persisted state.
Authentication and identity failures never reach collection policy. The route
container type and entry limit are checked before authentication; other
collection configuration is validated by the existing policy after
authentication, including on exhaustion.
This does not bind a callback to a specific collection step or prevent replay:
adapters must enforce the current step and shared deadline/transition budgets,
atomically claim that step and persist the attempt count before acting, and
reload/revalidate on conflicts. There is no endpoint, SDK cryptography, state
store, target authorization, or telephony operation in this helper.

`resolve_claimed_gather_event` adds the repository's injectable atomic claim
boundary to that composition. It validates the complete trusted keypad policy
before authenticating or claiming, then admits exactly one callback for the
trusted `(workspace_id, call_sid, step_id)` key. Invalid configuration and
rejected callbacks leave the step unclaimed; an authenticated replay raises
`CallbackReplayError` before keypad policy runs. Request fields cannot select
the claim key or retry state. Use `InMemoryCallbackClaimStore` only for offline
tests. Production still requires an authorized current-step check and a durable
conditional write, transactionally combined with related session state when
needed.

Run the synthetic v1/v2, plain/base64, exhaustion, configuration-isolation, and
authentication-order checks with `python -m tests tests.test_gather_event`.

### Authenticated speech admission boundary

`zentomic.speech_event.resolve_speech_event` combines form decoding, the
injected signature gate, account/call binding, and existing bounded speech
admission. Supply trusted session identifiers, attempts, maximum attempts,
and fallback. Only authenticated `SpeechResult` enters speech policy; request
fields cannot replace that configuration. Missing or blank speech retries
within the budget, oversized input is not admitted, and exhausted collections
fall back even when text is present. Accepted text is preserved unchanged.
When trusted `minimum_confidence_percent` is configured, authenticated
`Confidence` below that threshold or malformed follows the same finite retry
budget. An omitted score never blocks otherwise valid speech unless trusted
`require_confidence=True` is also configured. The presence rule can be used
without a threshold, in which case any valid bounded score is admissible.
Trusted `min_transcript_characters` can require a minimum trimmed length before
classification. Trusted `max_transcript_characters` can reduce the fixed
2000-character ceiling. Trusted `min_transcript_utf8_bytes` can require a
minimum trimmed UTF-8 size, while trusted `max_transcript_utf8_bytes` can
independently reduce the fixed 8000-byte
ceiling. Trusted `min_transcript_words` can require a minimum
whitespace-delimited word count; trusted `max_transcript_words` can reduce the
fixed 1000-word ceiling. Trusted `min_transcript_lines` can require a minimum
line count, while trusted `max_transcript_lines` can reduce the fixed 2000-line
compatibility ceiling using Python's Unicode line-boundary rules.
Trusted `require_transcript_alphanumeric=True` retries punctuation-, symbol-,
and combining-mark-only results while accepting Unicode letters and numbers.
Trusted `require_transcript_printable=True` retries results containing control,
format, surrogate, or line-separator code points across the original text.
Cross-dimension policy is validated for feasibility:
minimum characters must fit within the byte ceiling, and minimum words must fit
within both character and byte ceilings. The byte minimum must also be reachable
within the character ceiling after the required word and line separators are reserved.
Authenticated callback fields cannot raise or replace any of these policies.

The result is a `SpeechDecision`, not a classifier call or routing decision.
Authentication and identity failures never reach speech policy. As with the
keypad boundary, policy configuration is validated after authentication.
An injected validator cannot rewrite or invent the text consumed by policy.
The existing decision representation omits transcripts, but explicit access
and serialization still need privacy controls. Caller text remains untrusted.

`resolve_claimed_speech_event` adds the injectable atomic claim boundary used
by keypad callbacks. It validates the trusted fallback and retry budget before
authenticating or claiming, then admits one callback for the trusted
`(workspace_id, call_sid, step_id)` key. Invalid policy and rejected callbacks
leave the step unclaimed. An authenticated replay raises `CallbackReplayError`
before speech policy sees or returns caller text. Request fields cannot select
the claim key or retry state.

Account/call binding is not step binding or replay protection. Before acting,
adapters must enforce the current speech step, deadline and transition budget,
atomically claim the step and persist attempts, and reload/revalidate on
conflicts. A `classify` result does not authorize spending: separately enforce
model/token/cost limits and workspace access, then validate and confirm any
proposed intent. No endpoint, SDK cryptography, model call, persistence, or
telephony operation is added.

Run synthetic v1/v2, plain/base64, silence, exhaustion, validator-isolation,
and authentication-order checks with `python -m tests tests.test_speech_event`.

### Authenticated forwarding outcome boundary

`resolve_dial_result_event` composes POST/form decoding, the injected signature
gate, parent call binding, and Number outcome policy. It also requires an exact
match of `DialCallSid` to the already known child for the current dial step.
Twilio identifies that child in its
[Dial action parameters](https://www.twilio.com/docs/voice/twiml/dial#action).
This strict helper rejects a missing or different child before policy; do not
use it until the expected child has been obtained from trusted session state.
Never initialize expected identifiers from the same request being validated.

```python
from urllib.parse import urlencode
from zentomic.dial_event import resolve_dial_result_event

# Synthetic fixture and fake validator only, not production authentication.
event = {
    "httpMethod": "POST",
    "headers": {"Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": "A" * 27 + "="},
    "body": urlencode({"AccountSid": "demo-account", "CallSid": "demo-parent",
                       "DialCallSid": "demo-child", "DialCallStatus": "busy",
                       "CallStatus": "in-progress"}),
}
decision = resolve_dial_result_event(
    event, public_url="https://example.com/voice/dial-result",
    validator=lambda url, fields, signature: True,
    expected_account_sid="demo-account", expected_call_sid="demo-parent",
    expected_dial_call_sid="demo-child", fallback_target="demo-reception",
    fallback_used=False,
)
assert (decision.action, decision.target) == ("fallback", "demo-reception")
```

All keyword arguments must come from trusted workspace configuration/session
state. `expected_call_sid` binds the parent, not the dialed child. Invalid
fallback configuration or expected child identifiers fail before authentication;
both are limited to 256 UTF-8 bytes by the shared target/identifier boundary.
Even with `fallback_used=True`, invalid identity or `DialCallStatus` is rejected;
parent `CallStatus` cannot substitute for it. V1/v2 and plain/base64 forms use
the same existing transport rules. Only an immutable `DialDecision` is returned,
without raw fields, logging, target resolution, or provider calls.

This proposes a decision, not permission to execute it. Repeated valid callbacks
can return the same decision. Atomically claim the expected step and mark
fallback used against the loaded session version before acting; reload and
revalidate on conflict. Authentication does not supply replay protection or
workspace authorization. No session lookup, persistence, endpoint, TwiML response,
or actual forwarding is implemented. Conferences and child status callbacks
remain unsupported.

### Call lifecycle status classification

`is_terminal_call_status` distinguishes a call leg's terminal outcomes from
known active states. This is separate from the forwarding fallback policy:

```python
from zentomic.call_status import is_terminal_call_status

assert is_terminal_call_status("completed") is True
assert is_terminal_call_status("no-answer") is True
assert is_terminal_call_status("in-progress") is False
```

Terminal values are `completed`, `busy`, `failed`, `no-answer`, and `canceled`;
`queued`, `ringing`, and `in-progress` return `False`. Missing, unknown, or
non-string values raise a generic `ValueError`. Matching is exact, without
normalization. Inputs longer than the longest supported value are rejected
before set lookup, bounding work for direct callers as well as webhook paths.
This is an application input limit, not a provider body-size policy. These are
[Twilio Call Status values](https://www.twilio.com/docs/voice/api/call-resource#call-status-values),
not subscription event names such as `initiated` or `answered`. `completed`
does not prove a human answered or a business task succeeded.

Use authenticated `CallStatus` bound to the expected account and call leg,
not `DialCallStatus`. A child leg ending does not imply the parent call ended.
Twilio documents that status callbacks can arrive out of order. This helper
classifies only the supplied value; a future adapter must atomically deduplicate
updates and prevent delayed active events from reopening terminal state.
It does not authorize cleanup, persist state, end calls, expose an endpoint,
or make provider requests. Unknown statuses must not trigger cleanup or reopen
a session. Synthetic tests cover all values, strict rejection, and composition
with the injected authentication gate across both proxy formats and encodings;
they do not verify real signatures or delivery ordering.

`advance_call_status` adds a pure application policy for retaining progress:

```python
from zentomic.call_status import advance_call_status

assert advance_call_status(None, "ringing") == "ringing"
assert advance_call_status("in-progress", "queued") == "in-progress"
assert advance_call_status("ringing", "completed") == "completed"
assert advance_call_status("completed", "ringing") == "completed"
assert advance_call_status("completed", "failed") == "completed"
```

`None` denotes no stored observation. Active progress follows the project order
`queued` < `ringing` < `in-progress`, allowing missing intermediate events. The
first stored terminal outcome is retained, including for conflicting terminal
observations. This is an application retention policy, not reconstruction of
provider event order or reconciliation of conflicting outcomes. Both statuses
are strictly validated, even after termination; only the stored value may be
`None`. Invalid state is rejected without reflecting its contents.

Authenticate and bind the incoming callback to the same account and call leg
before using this helper. Read current state from trusted workspace-scoped
storage, then conditionally save against the version read. If another writer
wins, reload and recompute; an unconditional write can still lose terminal
state. Returning an unchanged or terminal value does not deduplicate delivery
or authorize repeated cleanup. Atomic storage, reconciliation, idempotent side
effects, and parent/child call coordination remain future adapter work.
Offline tests cover every known state pair and delayed/duplicate sequences.
`tests/test_call_status_flow.py` also composes transport decoding, mocked
signature verification, call binding, and lifecycle transitions across both
proxy formats and body encodings. It checks that rejected callbacks leave the
local state unchanged and signature failures never reach the transition policy.
These are sequential in-memory checks, not database concurrency or real
signature validation tests.

For a reusable authenticated boundary, use
`zentomic.call_status_event.advance_call_status_event(current_status, event, ...)`.
It composes the existing transport, injected signature validator, account/call
binding, and monotonic transition policy, returning only the proposed status:

```python
# example: compile-only
from zentomic.call_status_event import advance_call_status_event

proposed_status = advance_call_status_event(
    current_status, event,
    public_url=configured_status_url,
    validator=trusted_request_validator.validate,
    expected_account_sid=session_account_sid,
    expected_call_sid=session_call_sid,
)
```

All configuration and current state above must be loaded from trusted,
workspace-scoped sources. Invalid stored state fails before signature validation.
Even after a terminal observation, every callback must authenticate, match the
expected leg, and contain a valid `CallStatus`; `DialCallStatus` is not a substitute.
No request fields are returned or logged. The helper does not save state, send
an HTTP acknowledgment, or authorize side effects. The conditional-write and
idempotency requirements above still apply. Tests use synthetic events and an
injected mock validator, not a live SDK or database.

`observe_call_status_event(event, ..., workspace_id=..., store=...)` adds an
injectable conditional-storage boundary. It validates the trusted key and store
shape, authenticates and binds the callback, validates `CallStatus`, then loads
the exact `(workspace_id, expected_call_sid)` snapshot and writes against its
revision. Signed form fields cannot replace the workspace, call, or revision.
Invalid callbacks never read or write the store; a concurrent update raises
`StatusConflictError`, so retry the complete operation to authenticate and load
again. Duplicate or delayed observations return the store's unchanged snapshot
and do not authorize cleanup. Returned snapshots must exactly match the requested
monotonic transition and revision change. Loaded and returned revisions must stay
within the shared `0..10**38 - 1` store contract; malformed or contradictory
adapter results fail closed. The included in-memory store makes this flow testable
offline; production still requires authorized durable conditional writes and
idempotent side effects.

`zentomic.dynamodb_call_status_store.DynamoDBCallStatusStore` now implements the
same store boundary using an injected low-level DynamoDB client. Construction
does no I/O and imports no AWS SDK. Its operations use consistent reads and
conditional updates, including for duplicate/delayed observations, without
replacing unrelated attributes. Only conditional-check write failures become
`StatusConflictError`; malformed stored state is never treated as a missing call.
The fixed dedicated-table schema, timeout/retry responsibilities, retention
limitations, and synthetic-only validation are described in
[DynamoDB lifecycle storage](docs/dynamodb-call-status.md). No table, client,
credentials, production wiring or cloud integration tests are supplied.

`retry_call_status_event(..., max_conflict_retries=2)` provides that complete
retry loop for local adapter composition. It revalidates the signature and call
binding, reloads the snapshot, and recomputes after each conflict. Only
`StatusConflictError` raised by the conditional `observe` write is retried, with
an explicit limit from zero through eight. A similarly named error from the
authentication, load, or validation phase propagates immediately rather than
being mistaken for write contention. Invalid callbacks and every other adapter
failure also stop immediately. An optional trusted
`before_retry(retry_number)` hook runs only when another attempt remains, before
the next authentication. It can implement bounded, runtime-aware backoff or
abort by raising, without receiving the callback or storage exception. The
helper does not otherwise sleep, acknowledge the webhook, call a provider, or
make downstream effects idempotent, so production code must still supply an
appropriate backoff and idempotency policy.

`status_conflict_retry_delay_ms(retry_number)` provides a pure exponential
backoff ceiling for that hook. Its defaults yield 25, 50, 100, 200, then at most
400 milliseconds; custom base and maximum delays are positive integers capped
at 10 seconds. It does not sleep, sample a clock, inspect callback data, or use
randomness. A runtime adapter can wait for the returned duration only when its
fresh remaining-time budget allows it.

`jittered_status_conflict_retry_delay_ms(..., randbelow=...)` samples full
jitter from zero through that ceiling so contending writers do not all retry at
the same boundary. The trusted sampler follows the `secrets.randbelow` contract:
it receives one exclusive upper bound, is called exactly once after policy
validation, and must return an exact integer in range. The helper rejects a
malformed result and propagates sampler failures. It does not sleep or read
callback/storage data.

`budgeted_status_conflict_retry_delay_ms(...)` additionally caps that sampling
range using a fresh trusted invocation remaining-time reading and a cleanup
reserve. `minimum_retry_attempt_ms` also retains time for the next complete
authentication/load/write attempt instead of allowing the backoff itself to
consume all non-cleanup time. It returns `None` without sampling when both
reservations cannot be preserved, so the hook can abort before another attempt.
None of these timing values may come from callback fields.

```python
# example: compile-only
from secrets import randbelow

from zentomic.call_status_event import make_budgeted_status_conflict_retry_hook

before_status_retry = make_budgeted_status_conflict_retry_hook(
    invocation_remaining_ms=trusted_runtime_remaining_ms,
    wait_ms=trusted_runtime_wait_ms,
    randbelow=randbelow,
    reserve_ms=500,
    minimum_retry_attempt_ms=100,
)
```

The hook factory validates trusted dependencies and fixed timing policy before
authentication, without reading runtime state or sampling randomness. On every
conflict it reads remaining time, passes the sampled integer delay to the
injected waiter, then reads remaining time again before allowing another
attempt. This post-wait check closes the gap when wait overhead or runtime drift
uses more budget than the sampled delay. The second reading may stay equal only
for a zero-delay sample; a positive sample must consume at least that many
milliseconds or the malformed waiter/runtime pair fails closed. An
impossible increase also fails closed as an invalid runtime source. Across
conflicts, each fresh pre-wait reading must not exceed the preceding post-wait
reading, preventing a stale or reset runtime source from restoring spent budget.
Create a new hook for each invocation so this monotonic history is not shared.
If the cleanup and next-attempt
reservations cannot both fit, it raises `StatusRetryBudgetExhaustedError` before
sampling or after waiting, so `retry_call_status_event` does not start another
authentication/load/write attempt. Invalid runtime readings and sampler or
waiter failures also propagate and fail closed. The adapter remains responsible
for supplying a real bounded wait primitive; the scaffold does not import a
sleep function or read a Lambda context.

For a trusted Lambda handler context, `make_lambda_status_conflict_retry_hook`
binds the same backoff policy to `get_remaining_time_in_millis`, using the
fail-closed context validation from timeout admission. This executable example
uses a synthetic wait, so it neither sleeps nor contacts a service:

```python
from zentomic.lambda_budget import make_lambda_status_conflict_retry_hook

class SyntheticRetryContext:
    def __init__(self):
        self.remaining_ms = 1_000

    def get_remaining_time_in_millis(self):
        return self.remaining_ms

context = SyntheticRetryContext()
waits = []

def synthetic_wait(delay_ms):
    waits.append(delay_ms)
    context.remaining_ms -= delay_ms

before_retry = make_lambda_status_conflict_retry_hook(
    context=context, wait_ms=synthetic_wait,
    randbelow=lambda upper: upper - 1,
    reserve_ms=500, minimum_retry_attempt_ms=100,
)
before_retry(1)
before_retry(2)
assert waits == [25, 50]
assert context.remaining_ms == 925
```

Pass this hook as `before_retry` to `retry_call_status_event` and create a new
hook per invocation. Construction validates the method and fixed policy but
does not sample runtime; successful first attempts need no backoff readings.
Each conflict samples before and after the injected wait. Exhaustion or invalid
context readings prevent the next authentication/load/write attempt, and
runtime exceptions are replaced with a stable diagnostic without context
details. Supply a real bounded waiter in a production adapter. This hook does
not limit the initial attempt or enforce dependency timeouts; those remain
separate admission requirements.

To also bound backoff by a fixed persisted call deadline, supply both
`deadline_ms` and a trusted `now_ms` callable in the same timestamp domain.
Construction validates these inputs without sampling either clock. Every
before/after-wait reading caps invocation time by remaining call time before
reserving cleanup and the next attempt. Expiry prevents another authenticated
storage attempt, even if the Lambda invocation has ample time left. Clock
rollback and increasing runtime readings are rejected independently, so the
tighter bound cannot hide a reset in the other clock. Omit both options for
the original invocation-only behavior. Use trusted session state and a fresh
clock, never callback fields or a deadline restarted on each retry.

```python
from zentomic.lambda_budget import make_lambda_status_conflict_retry_hook

class SyntheticCallRetryContext:
    remaining_ms = 30_000
    current_ms = 9_399

    def get_remaining_time_in_millis(self):
        return self.remaining_ms

context = SyntheticCallRetryContext()
waits = []

def synthetic_call_wait(delay_ms):
    waits.append(delay_ms)
    context.remaining_ms -= delay_ms
    context.current_ms += delay_ms

before_retry = make_lambda_status_conflict_retry_hook(
    context=context, wait_ms=synthetic_call_wait,
    randbelow=lambda upper: upper - 1,
    reserve_ms=500, minimum_retry_attempt_ms=100,
    deadline_ms=10_000, now_ms=lambda: context.current_ms,
)
before_retry(1)
assert waits == [1]  # Only 601 ms remain in the call, despite 30 s of runtime.
assert context.current_ms == 9_400
```

### Offline webhook form decoding

`parse_form_body` prepares form-encoded callback input for a future adapter:

```python
from zentomic.webhook import parse_form_body

fields = parse_form_body("Digits=1&Optional=", is_base64_encoded=False)
assert fields == {"Digits": "1", "Optional": ""}
```

Pass the proxy event's `body` and `isBase64Encoded` flag as described in the
[API Gateway proxy contract](https://docs.aws.amazon.com/apigateway/latest/developerguide/set-up-lambda-proxy-integrations.html).
The helper accepts UTF-8 text or strict base64, with a project limit of 16 KiB
on the decoded body and 128 fields. It also bounds input before decoding.
Empty bodies produce an empty dictionary; blank values and unknown fields are
retained. Names are case-sensitive. Form decoding happens once, including `+`
as space, using [Python's form parser](https://docs.python.org/3/library/urllib.parse.html#urllib.parse.parse_qsl).
Malformed escapes, invalid UTF-8/base64, missing `=`, empty field names, and
duplicate decoded names raise `ValueError`. Error messages omit request data.

This does not expose an endpoint or authenticate a webhook. A future adapter
must enforce POST and `application/x-www-form-urlencoded`, validate the provider
signature against the correct public URL and all form fields, authorize the
workspace, and atomically deduplicate callbacks before routing or persisting
state. Keep the original event for signature validation; do not filter fields,
decode them again, log the body, or treat a successful parse as authentication.
Only after those checks should `fields.get("Digits")` feed `resolve_gather`
with trusted session state. Malformed requests must be rejected, not treated
as silence or allowed to consume a collection attempt.

`parse_form_event` adds offline transport checks around the body decoder:

```python
from zentomic.webhook_event import parse_form_event

fields = parse_form_event({
    "httpMethod": "POST",
    "headers": {"Content-Type": "application/x-www-form-urlencoded"},
    "body": "Digits=1",
    "isBase64Encoded": False,
})
assert fields == {"Digits": "1"}
```

It accepts REST v1 (including an omitted version) and HTTP v2 proxy events,
requires POST, and accepts only form content with an optional UTF-8 charset.
Content-Type values are limited to 128 characters before trimming or media-type
matching, bounding work on untrusted headers without changing accepted syntax.
The top-level event and nested v2 request containers are read from bounded item
snapshots, so concurrent dictionary mutation cannot mix transport fields from
different states during one parse.
Each header map is snapshotted up to one entry beyond its 128-field limit, so a
changing mapping or misleading collection subtype cannot bypass the bound.
Header names must be plain strings using the bounded ASCII HTTP-token grammar
before case-insensitive matching. The signature gate reapplies this same name
validation when it rescans the event after body parsing. A v1 multi-value
Content-Type list is also snapshotted up to two entries before enforcing its
single-value contract, so concurrent resizing cannot bypass ambiguity checks
or escape as an indexing error. Duplicate or
conflicting content types are rejected,
including v2 comma-joined duplicates; an exact single-value v1 mirror in
`headers` and `multiValueHeaders` is accepted. These formats follow the
[AWS proxy payload reference](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html).
Other media-type parameters are intentionally unsupported. A missing body is
invalid, while an explicit empty string decodes to `{}`. The encoding flag
defaults to false only when absent. Invalid transport raises `ValueError`
without consuming a collection attempt. The original event is not modified.
This helper does not validate the path, authenticate the sender, or expose a
voice route: signature validation and workspace/session checks remain required
before acting on its result. The existing health handler is unchanged.

### Injected webhook signature gate

`zentomic.authentication.validate_form_event(event, public_url=..., validator=...)`
wraps transport parsing with a required signature-validation dependency. Inject
a validator created once with
`zentomic.twilio_signature.create_twilio_signature_validator(auth_token)` from
trusted application setup. The factory validates and UTF-8 encodes the secret
at initialization, then returns a dependency with the exact callable shape the
gate expects. This keeps configuration failures separate from rejected request
signatures and avoids re-encoding the secret for every callback. The standalone
`validate_twilio_signature(..., auth_token=...)` form remains available for
one-off checks. Both implementations are dependency-free and offline. An adapter
may instead inject a bound `twilio.request_validator.RequestValidator(...).validate`
method if it already uses Twilio's SDK.

Configured tokens must be nonempty UTF-8 strings of at most 256 bytes. Whitespace,
invisible controls and formatting marks, surrogates, and reserved Unicode
noncharacters fail during setup with a value-independent error. This catches
common secret-manager copy/paste damage without logging or returning secret text.

The gate passes the exact configured HTTPS public URL, every decoded form field,
and the `X-Twilio-Signature` value to the validator. Preserve the public path and
original query string; never derive the URL or expected account from untrusted
Host/forwarded headers or caller fields. Credentials and fragments in the URL
are rejected. The configured URL must also be UTF-8 encodable and no more than
4096 encoded bytes: clearly oversized values fail before content scanning, and
lone surrogate code points fail before the validator is called. This is an
application bound, not a provider URL limit. Valid Unicode and percent
escapes are passed unchanged, with no normalization or silent repair. Every `%`
must be followed by two ASCII hexadecimal digits; malformed escapes fail as
configuration errors before transport parsing or signature validation. Use
`%25` for a literal percent sign. Escape case, encoded separators, and original
query ordering are preserved exactly, not decoded and re-encoded. This is
not DNS, reachability, or live SDK compatibility validation. Account selection
and secret loading remain adapter responsibilities.

Missing, malformed, duplicate, or conflicting signatures fail closed. Signature
values are limited to their exact 28-character HMAC-SHA1 base64 shape before
pattern matching, bounding work on untrusted headers. The signature scan
independently snapshots each header map up to one entry beyond the shared
128-field limit and bounds string names to 128 characters before case folding.
This preserves the transport bounds even if an arbitrary event mapping changes
between reads. Header names are case-insensitive; an exact v1
single/multivalue mirror is accepted.
Only a validator result of boolean `True` releases the fields. False, truthy
non-booleans, and validator exceptions raise `ValueError` without exposing
dependency error details. Invalid transport never reaches the validator.

Tests cover Twilio's published form-signature vector, malformed and tampered
signatures, reusable factory configuration, and integration with the injected
gate, without real credentials or network access. This does not expose an
authenticated endpoint or validate live SDK compatibility. Production
integration still needs trusted secret loading, workspace/session authorization,
and atomic callback deduplication. A valid signature alone does not prevent
replay. Do not route or consume attempts until all checks succeed.

`validate_call_event` adds exact account/call binding on top of that gate:

```python
# example: compile-only
from zentomic.authentication import validate_call_event

# All configuration and session values below must come from trusted setup.
fields = validate_call_event(
    event,
    public_url=configured_callback_url,
    validator=trusted_signature_validator,
    expected_account_sid=session.account_sid,
    expected_call_sid=session.call_sid,
)
```

This integration sketch is not a configured endpoint. The helper first validates
the expected identifiers as nonblank UTF-8 strings of at most 256 bytes, then
authenticates the complete form, and only returns it when `AccountSid` and
`CallSid` exactly match the expected session. Missing, blank, oversized, or
mismatched fields fail with a generic
`ValueError` that does not include identifiers. No trimming, case conversion,
or provider identifier-format validation is performed. Clearly oversized trusted
values are rejected before whitespace scanning or encoding; multibyte identifiers
are checked by encoded length. Lone surrogates in trusted identifiers fail before
body decoding or signature validation, rather than being misreported as a
callback/session mismatch. Valid Unicode within the application limit is preserved
exactly, including distinct composed and decomposed spellings. Unknown and blank
optional fields remain available after successful validation.

Select and authorize the session within the intended workspace before supplying
these expected values. Never copy the callback's identifiers into the expected
arguments, which would make the comparison meaningless. Account/call binding
does not establish workspace ownership, verify the callback's current menu
step, or prevent replay. Atomic deduplication and persisted attempt/state checks
are still required before acting on an authenticated callback. The lower-level
`validate_form_event` remains available for non-call form webhooks.

### Confirmed intent routing

`resolve_intent` accepts an intent label from a future classifier and selects
only a target in the configured menu, after explicit caller confirmation:

```python
from zentomic.intent import resolve_intent

target = resolve_intent(
    "technical_support",
    {"sales": "team/Sales", "technical_support": "team/Support"},
    fallback_target="team/Reception",
    confirmed=True,
)
assert target == "team/Support"
```

Confirmation defaults to `False`. Only boolean `True` permits routing; truthy
values such as `"true"` or `1` do not. Unconfirmed, missing, malformed, and unknown
intents use the fallback. Labels match exactly, with no trimming or case
conversion. Menus may be empty or contain up to 128 routes. The resolver reads
at most 129 keys and rejects an oversized mapping before copying its values.
Labels must be nonblank UTF-8 strings of at most 256 bytes. Clearly oversized
labels are rejected before whitespace scanning,
encoding, or incoming-label lookup; multibyte labels use their encoded length.
Targets and the required fallback must also be no more than 256 UTF-8 bytes.
Invalid configuration raises `ValueError`, including
unused routes. Target identifiers are preserved, and the menu is not mutated.
Routing labels use the same encoding requirement as classifier allowlists:
surrogate code points in any configured label are rejected, even without
confirmation or after the confirmation retry budget is exhausted. Valid Unicode
labels retain their exact whitespace and normalization form. Malformed incoming
labels that are absent from a valid menu still fall back; they do not become
configuration errors.

This is an offline policy helper, not speech recognition or an AI integration.
It cannot establish whether a caller confirmed an intent. A future adapter must
derive confirmation from trusted call-session state for that specific intent,
not from model output or an untrusted webhook field. It must also authorize the
menu and all targets within the workspace. Use a human reception target as the
fallback for ambiguous or unconfirmed requests. No calls or messages are sent.

#### Bounded keypad confirmation

`resolve_intent_confirmation` turns one completed confirmation collection into
an immutable `GatherDecision`. Use `render_dtmf_gather` with a trusted prompt
such as "For Support, press 1 to confirm or 2 for reception":

```python
from zentomic.intent import resolve_intent_confirmation

decision = resolve_intent_confirmation(
    "1", "technical_support", {"technical_support": "team/Support"},
    fallback_target="team/Reception", attempts=0,
)
assert (decision.action, decision.target, decision.attempts) == (
    "route", "team/Support", 1,
)
```

Only exact ASCII `1` confirms; `2` immediately returns `fallback`. Silence and
other input return `retry` without a target until the final attempt, then
`fallback`. The default budget is three collections. A valid confirmation on
the last attempt still routes. Missing, malformed, or unknown pending intents
immediately fall back, including for `1`. Each completed collection increments
the count once, unless the budget was already exhausted, in which case it
always falls back without incrementing. All configuration is validated first.

Pass `hangup_digit="9"` to optionally offer an explicit exit during confirmation.
For a known pending intent with budget remaining, that exact digit returns
`GatherDecision("hangup", None, attempts + 1)`, including on the last attempt.
The key must be a single DTMF symbol other than the reserved `1` and `2`;
invalid keys are rejected even for unknown intents or exhausted budgets.
The default `None` preserves existing behavior. Missing/unknown intents and
exhausted budgets still fall back, even if the exit key was pressed. Mention
the configured exit in the prompt, persist a `hangup` decision as terminal,
and render `render_hangup()` without forwarding or collecting another digit.

This is an offline policy, not proof that a real caller confirmed. A future
adapter must authenticate the callback, bind it to the current confirmation
step and its trusted pending intent, atomically deduplicate it, and persist the
returned count and decision before rendering a retry or forwarding. Never use
caller/model-supplied intent, confirmation flags, or attempt counts as that
state. Do not accept a late confirmation for a changed intent or completed
step. Route targets and the human fallback require workspace authorization.
No new endpoint, session store, AI request, or telephony operation is added.

#### Authenticated confirmation boundary

`zentomic.confirmation_event.resolve_confirmation_event` composes form decoding,
signature validation, trusted account/call identity binding, and the bounded
confirmation policy above. Only authenticated `Digits` supplies the choice;
missing input is silence. Callback intent labels, confirmation flags, targets,
and attempt counts never replace trusted state. Routes are snapshotted before
the validator runs, and its private field copy cannot rewrite the choice.

```python
# example: compile-only
from zentomic.confirmation_event import resolve_confirmation_event

decision = resolve_confirmation_event(
    event, pending_intent=session.pending_intent, routes=workspace.intent_routes,
    public_url=config.confirmation_url, validator=signature_validator,
    expected_account_sid=workspace.account_sid, expected_call_sid=session.call_sid,
    fallback_target=workspace.fallback_target, attempts=session.confirmation_attempts,
    max_attempts=3, hangup_digit="9",
)
```

This integration sketch requires trusted configuration and a real signature
validator. Authentication does not prove that this is the current confirmation
step. Atomically claim the unchanged step and pending intent, enforce deadlines
and transition limits, and persist the result before acting. Reload and
revalidate on conflicts; a late confirmation must not confirm a changed intent.
Workspace destination authorization remains separate. Intent route maps are
limited to 128 entries and oversized maps are rejected before authentication
or value copying. The helper performs no
persistence, classification, rendering, or dialing. Offline tests cover both
proxy formats and body encodings, rejected authentication, policy-field
spoofing, validator mutation, missing input, and bounded confirmation choices.

## Packaging and integration tests

### Optional local package installation

`pyproject.toml` makes the scaffold installable so its helpers and
`python -m zentomic` can be used outside the repository directory. Runtime
dependencies remain empty; the root-based test and smoke commands above still
require no installation. Packaging uses
[setuptools configuration](https://setuptools.pypa.io/en/latest/userguide/pyproject_config.html).

For editable development in an activated virtual environment, run
`python -m pip install -e .` from the repository root. This may download build
tools, but does not contact AWS, Twilio, or OpenAI. For an offline wheel build,
use an environment with pip, setuptools 68 or newer, and wheel already installed:

```sh
python -m pip wheel --no-index --no-deps --no-build-isolation --wheel-dir dist .
python -m pip install --no-index --no-deps dist/zentomic-0.1.0-py3-none-any.whl
```

The wheel includes only the `zentomic` package, its `py.typed` marker, and
distribution metadata, not the test package or local configuration files. The
marker advertises the package\'s inline type annotations to compatible static
type checkers. CI verifies that the marker survives a wheel build and install.
Keep running the test suite from the repository root. Building or installing
locally does not publish a package or produce a deployable Lambda bundle; there
is no release or deployment automation. Version `0.1.0` identifies this offline
scaffold, not the production service.

### Cross-module tests

`tests/test_voice_flow.py` exercises the offline cross-module contract: a
synthetic authenticated callback, bounded confirmation, forwarding XML, and a
terminal outcome, including the one-fallback limit. It covers both proxy
formats and body encodings, rejected account/call bindings, and preservation
of test-owned attempt/fallback state despite conflicting signed form fields.
Forwarding callbacks use `resolve_dial_result_event`, including a transition
from a synthetic support child to a separately established reception child.
Missing, unrelated, or delayed support-child results cannot finish the active
fallback or reach outcome policy; valid reception results respect the consumed
fallback flag. This checks child identity binding, not atomic step claims.
The test harness is not an application adapter: its fake validator does not
verify cryptography, and its local state does not implement persistence,
workspace authorization, current-step binding, or replay prevention.

`tests/test_speech_flow.py` extends that contract through speech admission,
a mocked classifier, strict response parsing, and a separately authenticated
confirmation before forwarding XML. The flow uses `resolve_speech_event` and
`resolve_confirmation_event`, checking the exact configured URL and decoded
fields passed to the fake validator at each stage across both proxy versions
and body encodings. It checks that rejected callbacks, silence,
oversized speech, and exhausted budgets never invoke the classifier; malformed
model output cannot become a confirmed route; and signed extra fields cannot
supply confirmation or reset test-owned budgets. A route removed from trusted
configuration between classification and confirmation falls back to reception;
the old pending label and signed target fields cannot restore that destination.
This models a configuration reload, not an atomic configuration/step claim.
These tests use synthetic
transcripts and share the same fake-authentication and persistence limitations.

`tests/test_budget_flow.py` demonstrates the deadline boundary around that
mocked classification step: authenticate first, read a fresh clock, pass the
remaining-budget timeout to the dependency, and read the clock again before
admitting its result. It checks insufficient budget, late-result rejection,
cleanup reserves, timeout granularity, and one unchanged deadline across
callbacks. Signed form fields cannot supply test-owned timing configuration.
The example also samples a trusted mock runtime's remaining invocation duration
after authentication on every collection. Integration checks cover the shorter
invocation cap, cleanup reserve and rounding, refusing to start when too little
runtime remains, ignoring caller-supplied runtime values, and a new invocation
never extending the fixed call deadline. Before parsing a classifier result,
the example samples both budgets again and discards output if either has
expired, even when the other still has time. Tests script runtime exhaustion
during classification, the positive one-millisecond boundary, and invalid
runtime readings. This final gate only checks expiry: it does not reserve time
for parsing, persistence, or transport. Any subsequent operation still needs its
own fresh admission check with an appropriate minimum and cleanup reserve.
Rejected callbacks read neither clock nor runtime budget. The runtime mock
only governs admission; scripted readings do not enforce cancellation or model
an actual Lambda timeout. An exhausted runtime may prevent even a serialized
hangup from reaching the provider.
The mock's `timeout_ms` keyword is not an SDK API, and these tests do not prove
provider cancellation, enforce a live timeout, or implement a production
adapter. A usable pending label still requires separate caller confirmation.

`tests/test_operation_timeout_invariants.py` independently enumerates legal
timeouts across 5,880 combinations of call time, invocation time, minimum,
maximum, cleanup reserve, and granularity. It checks that admission returns
the largest legal duration, or `None` when none fits. Another 220 cases check
unit scaling and large clock-origin shifts without floating-point loss.
These are deterministic offline policy checks, not runtime timeout enforcement.

## Layout

- `zentomic/handler.py`: health route and API Gateway proxy response handling.
- `zentomic/routing.py`: deterministic single-symbol DTMF menu selection and
  fallback.
- `zentomic/gather.py`: bounded collection retries with immutable decisions.
- `zentomic/gather_event.py`: authenticated keypad decisions with optional replay claims.
- `zentomic/budget.py`: individual and combined whole-call time/count admission and timeouts.
- `zentomic/lambda_budget.py`: operation timeout and lifecycle retry budgets from trusted Lambda context readings.
- `zentomic/speech.py`: bounded speech result admission before classification.
- `zentomic/speech_event.py`: authenticated speech admission with optional replay claims.
- `zentomic/classification.py`: strict JSON admission of allowlisted pending intents.
- `zentomic/dial.py`: one-fallback Number dial outcome policy.
- `zentomic/dial_event.py`: authenticated child-leg outcomes with optional replay claims.
- `zentomic/call_status.py`: strict terminal versus active call-leg classification.
- `zentomic/call_status_event.py`: authenticated lifecycle proposals and conditional writes.
- `zentomic/dynamodb_call_status_store.py`: injected low-level DynamoDB lifecycle reads and conditional writes, tested with synthetic clients only.
- `zentomic/callback_claim_store.py`: bounded local replay claims for adapter tests.
- `zentomic/intent.py`: allowlisted intent routing gated on caller confirmation.
- `zentomic/confirmation_event.py`: authenticated intent confirmation with optional replay claims.
- `zentomic/twiml.py`: offline collection, forwarding, voicemail, hangup, and pre-answer rejection rendering.
- `zentomic/voicemail.py`: sanitized Record action result admission and bounded duration policy.
- `zentomic/voicemail_event.py`: authenticated voicemail results with optional replay claims.
- `zentomic/voicemail_status.py`: sanitized recording availability and final-duration admission.
- `zentomic/voicemail_status_event.py`: authenticated recording status with optional replay claims.
- `zentomic/voicemail_status_store.py`: bounded local final-status storage, atomic expiry and purge receipts, tri-state inspection, retention tombstones, deadline extension and unscheduling, and authorized purge boundaries for adapter tests.
- `zentomic/webhook.py`: bounded form decoding with duplicate-field rejection.
- `zentomic/webhook_event.py`: offline POST/form proxy transport validation.
- `zentomic/authentication.py`: injected signature gate and trusted call-session binding.
- `zentomic/__main__.py`: credential-free local smoke check.
- `tests/test_handler.py`: offline standard-library unit tests.
- `tests/test_readme.py`: isolated executable Python examples and sketch syntax.
- `tests/test_routing.py`: menu validation, fallback, and side-effect tests.
- `tests/test_gather.py`: retry budgets, exhaustion, and input validation tests.
- `tests/test_budget.py`: shared deadlines, exact boundaries, and offline validation.
- `tests/test_lambda_budget.py`: synthetic runtime caps, fail-closed context validation, and authenticated retry integration.
- `tests/test_dynamodb_call_status_store.py`: exact DynamoDB request contracts, malformed state, modeled write races and authenticated conflict retries.
- `tests/test_voice_step_budget.py`: combined time/count admission without spending denied steps.
- `tests/test_voice_admission_flow.py`: authenticated multi-step redirect admission contracts.
- `tests/test_budget_flow.py`: authenticated classifier timeout and late-result contracts.
- `tests/test_intent.py`: confirmation, exact matching, and intent safety tests.
- `tests/test_intent_confirmation.py`: bounded keypad confirmation and renderer composition.
- `tests/test_twiml.py`: collection/ending structure, XML escaping, and renderer limits.
- `tests/test_voicemail_event.py`: voicemail result admission, authentication, privacy, and replay claims.
- `tests/test_voicemail_status.py`: recording-status admission, authentication, privacy, and replay claims.
- `tests/test_voicemail_status_store.py`: final-status idempotency, isolation, capacity, deletion, atomic expiry and purge receipts, tri-state inspection, expiry/purge, and contention.
- `tests/test_voicemail_status_store_event.py`: authenticated final-status storage composition.
- `tests/test_speech_gather.py`: speech-only XML, timeout bounds, and offline safety.
- `tests/test_speech.py`: speech budgets, text limits, and confirmation separation.
- `tests/test_classification.py`: classifier schema, byte limits, and confirmation separation.
- `tests/test_speech_flow.py`: authenticated speech-to-confirmation cross-module contracts.
- `tests/test_dial.py`: forwarding structure, destination validation, and offline safety.
- `tests/test_dial_result.py`: outcome policy, fallback exhaustion, and offline composition.
- `tests/test_call_status.py`: lifecycle values, rejection, and authenticated composition.
- `tests/test_call_status_flow.py`: authenticated lifecycle sequences and rejected updates.
- `tests/test_persisted_call_status_event.py`: authenticated conditional lifecycle writes.
- `tests/test_callback_claim_store.py`: replay claims, isolation, capacity, and contention.
- `tests/test_webhook.py`: encoding, parser limits, and offline routing integration.
- `tests/test_webhook_event.py`: proxy formats, media types, and transport rejection.
- `tests/test_authentication.py`: signature gate, dependency failures, and privacy.
- `tests/test_call_authentication.py`: account/call binding and rejection before routing.

## Development boundaries

For synthetic callback replay tests, `InMemoryCallbackClaimStore` in
`zentomic.callback_claim_store` atomically claims exact
`(workspace_id, call_sid, step_id)` keys. The first claim returns `True`; an
identical replay returns `False`, allowing a local adapter test to prove that it
would skip repeated routing, model, or telephony effects. Derive `step_id` from
trusted persisted call state after authenticating and binding the callback,
never from an untrusted form field. Different workspaces, calls, and steps are
isolated. All identifiers are preserved exactly and must be nonblank UTF-8
strings of at most 256 encoded bytes.

```python
from zentomic.callback_claim_store import InMemoryCallbackClaimStore

claims = InMemoryCallbackClaimStore(max_entries=10)
assert claims.claim("demo-workspace", "demo-call", "menu-attempt-1") is True
assert claims.claim("demo-workspace", "demo-call", "menu-attempt-1") is False
```

The claim store is bounded by a positive `max_entries` constructor argument
(default 1000). At capacity, a new key raises `CallbackClaimCapacityError`, while
an already claimed key still returns `False`. Claims are never evicted or reset,
and claim checking plus insertion share one lock. This supports deterministic
single-process concurrency tests but provides no TTL, payload fingerprinting,
distributed coordination, or durable storage. Production Lambda adapters need
an atomic durable claim keyed to the authorized current step; they must fail
closed on storage errors and commit the claim together with relevant state when
the workflow requires one transaction.

An injectable `DynamoDBCallbackClaimStore` now supplies a conditional-put
implementation of the same claim protocol. It requires a dedicated existing
table and a trusted low-level client; construction performs no I/O. See
[DynamoDB callback claims](docs/dynamodb-callback-claims.md) for its exact key
schema, request admission hook, uncertain-write behavior and retention limits.
It is not a transaction with session state or an exactly-once effect receipt.
Local tests use fake clients only; no production integration is configured.

`validate_and_claim_call_event` composes the existing form transport,
injected signature gate, exact account/call binding, and an atomic claim. Its
workspace, call and step key comes only from trusted arguments, never signed
form fields. It returns the authenticated field snapshot once and raises
`CallbackReplayError` on a replay, so local adapter tests can prove that policy
or effect code is skipped. Invalid transport, signatures and call bindings do
not consume a claim. Claim-capacity and storage failures propagate to keep the
boundary fail-closed. Validate trusted operation configuration before using
the helper; it deliberately claims before downstream effect execution.

This composition remains an offline seam, not an exactly-once delivery
guarantee. A production implementation must authorize the workspace, verify
the current persisted step, and use a durable conditional write. When a claim
and related state transition must succeed together, commit them in one
transaction. Do not retry an effect merely because a response was lost.

`resolve_claimed_gather_event` applies this seam to one bounded keypad step. It
first snapshots and validates routes, destinations, retry counts and the hangup
symbol, then authenticates, binds and claims before resolving `Digits`. That
ordering prevents bad trusted policy or rejected transport from poisoning a
valid step and prevents a replay from reaching collection policy. The helper
still does not persist the returned attempt count or execute its decision.

`resolve_claimed_speech_event` applies the same ordering to a bounded speech
step. It validates fallback and retry state, then authenticates, binds and
claims before admitting `SpeechResult`. Replays therefore cannot release caller
text for repeated classification. The helper still neither persists attempts
nor authorizes or invokes a model.

`resolve_claimed_confirmation_event` applies the claim boundary to a trusted
pending intent and its route snapshot. It validates all confirmation policy
before authentication, then binds and claims the exact step before reading
`Digits`. Replays cannot reconfirm an intent, and a route-map mutation during
the claim cannot replace the validated destination. Production code must keep
the pending intent, route revision and claim in one authorized current-step
transaction when those values must change atomically.

`resolve_claimed_dial_result_event` applies the claim boundary to a Number
action callback. It validates trusted fallback state, authenticates the parent
call, checks the exact expected child leg, and only then claims the dial step
before reading `DialCallStatus`. A delayed result from an earlier child cannot
consume the current step, and a replay cannot request the fallback twice. A
production transaction must bind the claim to the authorized current child and
atomically persist `fallback_used` before any new dial is placed.

For offline conditional-write experiments, `InMemoryCallStatusStore` in
`zentomic.call_status_store` keeps immutable status/revision snapshots under
exact `(workspace_id, call_sid)` keys. `load` returns revision 0 and status
`None` for an unseen key. After authenticating and binding a lifecycle callback,
pass its status to `observe` with the loaded `expected_revision`. A changed
monotonic status increments the revision; duplicate or delayed observations do
not. `StatusConflictError` requires reloading and recomputing, even when the
attempted observation would be a no-op. The first stored terminal outcome still
wins. Neither success nor an unchanged terminal value authorizes cleanup.

The constructor accepts a positive integer `max_entries` (default 1000), limiting
stored workspace/call pairs per instance. At capacity, a new key raises
`StatusCapacityError` without changing any state. Missing-key reads do not use
capacity, and existing keys can still advance or report revision conflicts.
The check and insertion share the same lock, including across different keys.
Records are never evicted to make room: forgetting a terminal observation could
allow a delayed callback to revive a call. This is an entry-count limit, not a
byte-memory bound or a TTL/retry policy. Use a fresh store only for a separate
synthetic test scenario, not to bypass a failure in an ongoing session.

Both `load` and `observe` require each identifier to be a nonblank UTF-8 string
of at most 256 encoded bytes (`MAX_STATUS_IDENTIFIER_BYTES`). This bounds
retained key size in addition to entry count. Oversized or invalid identifiers
raise a generic `ValueError` without reflecting their contents or consuming
capacity. Valid identifiers are kept exactly, without trimming, truncation or
Unicode normalization; this limit is not provider SID validation or workspace
authorization, and does not bound total Python object memory.

This is a synthetic local test double, **not production session persistence**.
Its lock coordinates only threads sharing one instance. It does not coordinate
Lambda invocations, authenticate or authorize callers, integrate callback
claims, store budgets/steps, expire records, or provide durable storage. Use
short-lived instances and synthetic identifiers only. Conditional lifecycle
write tests include two competing local threads and workspace/call isolation;
they do not establish distributed database concurrency guarantees.

Keep this public repository free of credentials, account identifiers, real phone
numbers, call transcripts, and customer data. Use synthetic fixtures only.
Local `.env` files are ignored and are not loaded by the scaffold.

Future increments can add mocked service adapters, call-session state, and
webhook validation. The signature gate has no configured production validator;
end-to-end authentication, workspace isolation, cryptographic signature
verification, transactional claim/session coordination, and deployment are
not implemented. The injected DynamoDB lifecycle and callback-claim adapters
have only synthetic tests, not configured or live-validated persistence
integrations.
Do not connect this scaffold to real call traffic until those
boundaries are designed and tested. Do not add automatic deployments or paid
service calls as part of routine development.
