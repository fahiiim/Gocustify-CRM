# Receptionist language and summary SMS fixes

## Findings

The Realtime voice session allowed automatic responses before the backend received
the caller's transcript. Language selection was largely a prompt instruction, and
the model could claim that a language change had been requested without checking
the caller's words. A profile language could also become the unknown caller's
language. English prompts included an unrelated Arabic self-reference example.

The SMS screenshot shows Telnyx HTTP 409, code **40306**, "Alpha sender not
configured". The call summary was created, but Telnyx rejected its delivery.
Bangladesh (+880) requires a registered alphanumeric sender ID. Application changes
cannot register or approve a sender with the carrier.

## Implemented behavior

- Unknown callers start in English. An optional, configured keypad language menu
  still works.
- Realtime waits for transcription, makes a bounded language decision on the first
  substantive caller utterance, then requests a response. Low confidence, an
  unsupported language, or a detection failure retains English.
- The selected language stays locked. Names, quotes, business facts and booking
  tool parameters do not change it. An explicit language-change tool call requires
  evidence in the latest caller transcript; keypad choices also change it.
- Detection uses the existing OpenAI chat client with no retry and a two-second
  overall deadline. It does not run again for ordinary turns after selection.
- Every Realtime response retains the business instructions and selected language,
  including tool continuations and short repeat prompts. Failed/empty transcription
  asks the caller to repeat. Arabic self-reference examples appear only in Arabic
  calls. The classic speech fallback also enforces English and avoids selecting a
  language from a clipped one-word greeting.
- Replies reuse the configured session instructions, so ordinary responses do not
  add a database reload. A language update refreshes those instructions.
- Emergency announcements do not queue an ordinary reply behind them. An urgent
  transfer that is unavailable produces a message-taking offer instead of silence.
- `TELNYX_ALPHANUMERIC_SENDER_ID` accepts the exact approved sender name. Plain SMS
  to Bangladesh uses it with `TELNYX_MESSAGING_PROFILE_ID`; other destinations and
  MMS retain their phone-number sender. This setting applies to the platform's
  shared messaging profile, not a separate brand registration for each tenant.
- Telnyx sender/profile errors show an actionable explanation without dumping the
  raw provider response into the inbox. Rejected summary SMS remains failed and
  can be retried after setup; provider acceptance is not proof of handset delivery.

## Required Telnyx setup

Registration status has not been confirmed. The local profile lookup could not
connect, and no live provider setting, call or SMS was changed during this work.

1. Open the Telnyx Mission Control Portal and locate the messaging profile used by
   the backend's `TELNYX_MESSAGING_PROFILE_ID`. Check its alphanumeric sender.
2. If there is no sender registered for Bangladesh, follow Telnyx's registration
   process. Telnyx requests the proposed sender, message type/example, company and
   brand details, website, country, monthly volume, account email, and business
   registration. Contact Telnyx at `alpha_sender_id@telnyx.com`; approval must be
   obtained before using a sender. Do not guess a brand value just to clear the error.
3. Attach the approved sender to that messaging profile and enable Bangladesh as an
   allowed destination. Use the exact approved name in backend configuration:

   ```dotenv
   TELNYX_MESSAGING_PROFILE_ID=<existing messaging profile ID>
   TELNYX_ALPHANUMERIC_SENDER_ID=<exact registered and approved sender>
   ```

4. Restart the deployed API and worker with that configuration. Retry one failed
   summary using the inbox's Retry control. Confirm the delivery receipt and the
   SMS on the handset. Alphanumeric senders are one-way; recipients cannot reply.

## Verification

Offline tests exercise the real Telnyx and OpenAI SDK serializers with mock HTTP
transports. They cover English/Spanish selection, uncertainty, language drift,
explicit requests, keypad selection during detection, duplicate transcripts,
transcription failure, approved sender routing, 40306 rejection, summary persistence
and retry. Existing booking, greeting, interruption and post-call summary tests
are also included in validation.

- Full backend regression run: **1,127 passed, 2 skipped, 1 deselected** in 607.53s.
  The skips are the Linux directory-permission and deployment shell syntax checks;
  the excluded test requires live Realtime access.
- Final focused voice/SMS/emergency regression run after the transport refinements:
  **157 passed**. The new regression file was also rerun with synthetic phone data:
  **20 passed**.
- Security guard tests: **4 passed**; repository security guard and `git diff --check`
  passed.

On Windows, these offline tests use a scratch-only event loop adapter because the
sandbox cannot create asyncio's normal socket pair. Provider traffic remains
mocked. This does not replace the Linux CI run or a real phone call.

No phone calls or SMS were sent. Live speech quality, actual sender approval, EC2
configuration and handset delivery still require verification after deployment.

## Provider references

- [Telnyx Bangladesh SMS guidelines](https://support.telnyx.com/en/articles/6596161-bangladesh-sms-guidelines)
- [Telnyx alphanumeric sender setup and restrictions](https://developers.telnyx.com/docs/messaging/messages/alphanumeric-sender-id)
- [Telnyx messaging error codes](https://support.telnyx.com/en/articles/6505121-telnyx-messaging-error-codes)
- [OpenAI Realtime VAD controls](https://developers.openai.com/api/docs/guides/realtime-vad)
