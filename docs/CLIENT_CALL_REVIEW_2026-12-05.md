# GoCustify client call review and local fixes

Date: 5 December 2026. Changes are local and uncommitted. No push, deployment, production database update, real call, real SMS, number purchase or Stripe charge was performed.

## What changed

| Client observation | Code change | What still requires deployment acceptance |
|---|---|---|
| One ring followed by about nine seconds of silence | Start the AI connection before awaiting the carrier answer. Move synchronous Telnyx operations and post-call summarization off the event loop. Save media-to-first-AI-audio latency on the call record. | Measure answer-to-first-audible-word on real inbound calls. Local tests prove ordering and concurrency; they do not establish a new carrier latency figure. |
| Knows the caller's name but says they are not on file | Keep CRM phone matching distinct from identity, patient registration and insurance. Do not reveal an inbound caller's stored name in the greeting/context. Scope contact lookup to the business and use the correct other-party number for outbound calls. | Review the actual business's records and hear the live conversation. A CRM contact is not proof of patient registration. |
| Confirmation message never arrived | Await the normal persisted SMS pipeline before reporting provider acceptance. Failed appointment, payment and vehicle messages remain failed with a reason. A failed reminder is eligible for retry. Booking success remains separate from SMS success. | Actual carrier delivery, destination permissions, sender registration and messaging-profile configuration. Provider acceptance alone does not prove receipt. |
| Purpose and MetLife PPO are missing from the platform | Add `record_caller_details`; persist purpose, carrier, plan type and `caller_reported` verification status. Show them in the Calls summary panel. | The caller must supply the details and the live model must invoke the tool. This records a statement; it does not verify insurance eligibility. |
| Switches to Arabic without a menu or request | Include every configured menu choice, including English. Buffer early keypad input until persona loading finishes. A booking's language parameter cannot change the conversation. Add an explicit caller-requested language tool and an owner-facing starting-language selector. | Set the business's menu to English/1 and Arabic/2, enable it, and confirm the spoken prompt and keypad behavior on a real phone. Existing business settings were not overwritten. |
| Cannot find or reschedule the appointment on a repeat call | Match formatted/canonical phones and contact-linked manual appointments within the business. Preserve caller notification details when changing a manual appointment. Support Unicode names. Failed or pending changes cannot be labeled successful. | Verify the connected calendar's actual credentials, selected calendar and synchronization. Only appointments imported/synced into the accessible calendar can be found. |
| Male Arabic voice introduces a female name and omits dental identity | Use the configured assistant name, or a generic receptionist identity when blank. Remove the Website's forced `Sarah` fallback. Ground business identity in the organization's business name and align Arabic self-reference with voice gender. | An existing explicitly saved name or custom greeting may still need owner editing. Check pronunciation and male/female voice selection by listening. |
| Wants physician, lawyer and HVAC tests | Add parameterized business/voice/prompt checks for dental, medical, legal and HVAC settings. | Actual business knowledge, providers, services and policies must be configured; local prompt checks do not certify clinical/legal advice or industry completeness. |
| Wants a website field for every business and real dealer search | Add validated website/inventory URL settings in the API and general persona UI; connect the business-profile website to call settings. Live inventory uses this business's database listings or bounded public JSON-LD listings. Preview stock is restricted to simulation. | Supply the real dealership URL. JavaScript-only inventories and sites without usable structured listings require a site-specific adapter/feed. No match leads to staff follow-up, not invented stock. |
| Book a test drive and send the actual car photo, price and details | Use tenant-scoped real inventory, actual business identity and the business SMS sender. Remove mandatory assumptions about providers named `Sales Desk` or services named `Test Drive`. Book first, then persist/send the actual available photo and details. Report messaging failures honestly. | A real MMS-capable sender and reachable image are needed. Photo/price are included only when the actual listing supplies them. |
| Find an outstanding balance and send a credit-card payment link | Add a scoped, name-checked open-invoice lookup. Require agreement before sending, disambiguate multiple invoices, preserve the recorded currency/amount, reuse an unchanged checkout link, and use card checkout. Do not mark an invoice paid for an unpaid checkout event. | Connect the business's Stripe account, issue the correct invoice for a service, and complete a test-mode checkout/webhook cycle. An unpriced service becomes a billing follow-up request. |
| Concern about the $33 Telnyx charge or extra numbers | Atomically claim provisioning, reuse an existing number including a suspended one, and block automatic retry after an uncertain paid order. Test concurrent requests and ambiguous failures without Telnyx access. | The historical charge remains unexplained. Compare the actual Telnyx invoice, number inventory, orders and usage records for that billing period. These local fixes are not evidence of what caused the charge. |

## Local verification

The new tests exercise mocked Telnyx/OpenAI/Stripe responses and an in-memory MongoDB substitute. An external-network guard prevents provider connections. Website tests use the existing Vitest setup.

- Focused backend acceptance: 58 passed with the normal password-hashing configuration. This includes 38 client/inventory checks plus legacy booking identity, browser routing, reminder and SMS-toggle checks. They cover real-inventory-to-booking-to-MMS payload behavior, failed delivery, repeated provisioning, formatted phone lookup, Arabic names, insurance persistence, actual balances and unpaid checkout events.
- Final dealership/disposition regression: 49 passed with normal hashing. This includes the additional approval case: a pending test drive stays pending, sends no confirmed vehicle MMS, and has a pending-approval call disposition. A confirmed test drive has a booked disposition. This final adjustment was tested separately after the full suite had been collected.
- Website: 32 tests passed across 12 files, including the general website field and starting-language selector.
- Website production build and bundle-size budget passed.
- Changed frontend files introduced no ESLint diagnostics. `AIReceptionist.jsx` retains its baseline 22 errors and one warning; the other changed frontend files are clean.
- Full backend regression: **987 passed, one skipped**, in 294.49 seconds. The skipped case is the explicitly opt-in real OpenAI Realtime test. No test failed in this run. These counts overlap the focused runs and must not be added together.

The Windows execution sandbox requires a test-only event-loop adapter because its ordinary socket-pair initialization blocks. The adapter is outside application code. Short temporary paths avoid Windows media-upload path-length failures. The final accelerated regression run lowers bcrypt fixture work to four rounds only inside its test process; production hashing remains unchanged. These runs are functional checks, not production performance benchmarks.

To reproduce the normal isolated receptionist checks on a regular development machine:

```powershell
& '.\Mabdel Backend\.venv\Scripts\python.exe' '.\Mabdel Backend\scripts\verify_receptionist_local.py'
```

To run the whole backend and Website suites:

```powershell
Set-Location 'Mabdel Backend'
& '.\.venv\Scripts\python.exe' -m pytest -p app.tests.offline_guard -q
Set-Location '..\Mabdel Website'
npm test
npm run build
npm run check:bundle-size
```

## Historical eight-item list

`docs/CLIENT_PUNCHLIST.md` contains eight older items under “Other client items,” last dated October. They are a useful reconciliation source; the screenshots do not establish that they are exactly the eight items meant in the latest message. Do not treat the old checkboxes or old test counts as current acceptance evidence.

| Historical item | Current code evidence and remaining work |
|---|---|
| Stripe OAuth redirect | Current flow uses Stripe Express account onboarding and returns to `/invoices?stripe=return`; the Website refreshes status on return. The `stripe=refresh` route does not automatically request a replacement expired onboarding link. Live account acceptance remains open. |
| Pay Now to Stripe checkout | Invoice payment-link generation and copying exist, and the receptionist now sends a real card link. A public invoice HTML page with a Pay Now button is a separate UI requirement, not established as complete by this patch. |
| Privacy/Terms links | Public `/privacy-policy` and `/terms-and-conditions` routes exist. Provider acceptance of the deployed content and links has not been checked. |
| Outlook Mail | Microsoft Graph mailbox OAuth, token refresh and mail sending exist with tests. Real mailbox consent/connectivity remains an account-level check. |
| Meta/WhatsApp/Facebook/Instagram credentials | Integration configuration and handlers exist. App review, tokens, account permissions and live inbound/outbound behavior require the relevant accounts. |
| Apple/Zoho Calendar | Generic CalDAV with an iCloud default and calendar synchronization exist. This does not prove a specific Zoho calendar is connected; Zoho Mail is a separate integration. |
| Recording-download XML error | Recording ingestion copies media locally and authenticated media/download handling has regression coverage. Test an affected deployed recording, including legacy records still referencing an expired provider URL. |
| Bulk Messaging group email population | Recipient resolution expands accessible group contacts and team members and deduplicates addresses. Bulk messaging tests cover group recipients. Actual sender configuration and live email delivery remain separate checks. |

## Deployment acceptance to close the reported items

1. Configure the target business name, industry, assistant name/voice, starting language, English/Arabic menu, website, providers/services and calendar. Review existing custom greetings for stale names or languages.
2. Call the chosen test number twice. Record time to first audible word, hear both language options, select Arabic, and confirm it stays selected. Confirm the greeting identifies the actual business.
3. Book, repeat-call lookup, reschedule and cancel the same appointment. Check the actual calendar and the persisted call actions. An approval request must remain pending until approved.
4. State “MetLife PPO” and the purpose. Inspect the Calls summary and distinguish the caller statement from insurance verification.
5. Check SMS/MMS provider acceptance and final carrier delivery separately. Test a deliberate failure and confirm the AI does not claim the text arrived.
6. For a dealership, request a real listing, confirm its actual price/photo, book a test drive and inspect both the appointment and received MMS. For an empty/unreadable inventory, expect staff follow-up.
7. For payment, select a real issued test invoice, confirm name/amount/currency and agreement, complete Stripe test checkout, and verify the signed paid webhook closes the invoice. An unpaid event must leave it open.
8. Reconcile the historical Telnyx charge against billing records. Do not purchase or release numbers merely to investigate it.

## Wider code-review findings

See `WORKFLOW_REVIEW_2026-12-05.md` for architecture and separate security/reliability findings outside these client-call fixes. Passing regression tests does not remove those findings or prove the production deployment matches this checkout.
