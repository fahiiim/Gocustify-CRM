# AI calls ending without speech — 10 December 2026

## Confirmed production cause

The supplied EC2 logs for the two calls at approximately 09:16–09:17 Dhaka time
(03:16–03:17 UTC) show:

1. Telnyx dialed, answered and opened the media WebSocket successfully.
2. OpenAI closed the Realtime connection with code 1013 and reason
   `insufficient_quota.credit_balance_exhausted`.
3. The classic speech fallback received HTTP 429 with
   `error.code = credit_balance_exhausted` and "You have no credits remaining."
4. The application saved `AI_CREDITS_EXHAUSTED` and ended the silent call.
5. There were zero transcript turns. Recording transcription was also rejected
   by the same OpenAI billing error, so no real conversation summary was available.

This confirms an exhausted OpenAI API credit balance for the key used by EC2.
It does not establish why that balance is empty. The account owner must check
the organization associated with that key and restore its API credits. Activating
an API key or paying for ChatGPT does not itself fund API usage.

## Changes

- AI outbound calls check actual voice generation before creating the call log or
  dialing Telnyx. Realtime checks the configured Realtime engine; classic checks
  the speech API. A model listing or the mere presence of a key is not sufficient.
- The check uses a short "Hello" prompt, sends no caller data, has an eight-second
  provider deadline and bounded cleanup, and closes its probe connection. Successful
  probes consume a small amount of OpenAI audio usage. There is no success cache:
  the next attempt checks provider availability again after billing is restored.
- WebSocket quota close reasons and structured provider errors produce safe,
  actionable errors. Billing failures are not retried or treated as temporary
  throughput limits. A failed check returns an error to the call form; no phone
  call is placed. Human-only calls do not require this OpenAI check.
- The existing stored audio failure is exposed in the call response and analysis
  panel. A carrier-completed call with failed AI audio is labelled "AI audio failed"
  instead of appearing as a successful recorded AI conversation.
- An atomic database claim prevents overlapping or repeated connected events from
  starting two streams. A rejected duplicate previously could hang up a healthy call.
- Recording/noise-suppression exceptions cannot turn a successfully started media
  stream into a failed one. A failure to persist the successful-start bookkeeping
  also does not terminate the working stream.
- Answer timestamps are recorded before stream/AI initialization, so initialization
  time is included in new call durations. Previously it could disappear from the
  displayed duration. Historical records were not rewritten.

The duplicate-start and optional-feature defects were reproduced independently in
regression tests. The production logs establish exhausted credits as the cause of
these two specific calls.

## Verification

Focused tests cover the exact 1013 quota close reason, HTTP 429 speech failure,
successful audio generation, absent audio, timeout/cleanup, safe error formatting,
no dial or call log on a failed check, human-only calls, connected-event overlap,
optional recording/noise failures, accurate answer time, and visible failure details.
UI tests cover the analysis alert and keeping the call form open on a billing error.

- Startup/readiness regressions: **18 passed**.
- Website: **48 tests passed**, and the production build passed.
- Security guard: passed; its **4 regression tests passed**.
- Full backend regression suite: **1,147 passed, 2 skipped, 1 deselected** in
  973.02 seconds. The skips are Linux-specific deployment checks; the excluded
  test requires live Realtime access.

Tests use mocked provider traffic and the existing scratch-only Windows event loop
adapter. No live phone calls or SMS were sent. Linux CI and a funded-provider phone
test remain separate acceptance checks.

## Production acceptance

1. Restore the API balance for the organization that owns EC2's configured key:
   [OpenAI API billing](https://platform.openai.com/settings/organization/billing/overview).
   If credits were already added, verify the organization/key association and review
   its usage. Do not share the key in chat or commit it to Git.
2. Deploy the reviewed code. An exhausted account should now receive an actionable
   error in the call form before the phone rings.
3. Once OpenAI accepts requests, make one authorized test call. Verify an audible
   greeting, two-way conversation, retained language, correct duration and transcript.
4. Verify a generated summary. SMS delivery additionally requires the approved
   Telnyx sender setup described in the separate language/SMS report.

Provider availability can change after a successful check; a probe does not reserve
credits for an entire call. These safeguards do not replace funded provider accounts
or a real post-deployment phone test.

References:

- [OpenAI prepaid billing](https://help.openai.com/en/articles/8264644-setting-up-and-managing-prepaid-api-billing)
- [OpenAI API errors](https://developers.openai.com/api/docs/guides/error-codes)
- [Telnyx media streaming and command retries](https://developers.telnyx.com/docs/voice/programmable-voice/media-streaming)
