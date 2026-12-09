# Client meeting implementation update

Date: 9 December 2026. This update follows the implementation audit of the client identified as **iPhone**. It describes local changes, not a production deployment or client acceptance.

## Application changes

| Audit requirement | Change | Verification boundary |
|---|---|---|
| R01, R07: receptionist and classic fallback | Classic calls use the same business tools as Realtime, including provider-aware scheduling, dealership search/test-drive workflows, requests and permission checks. Shared transcripts/request state and provider tool-call IDs are preserved. | Offline regression coverage. Funded OpenAI access and live speech/carrier acceptance still required. |
| R15: public comment replies | Comment webhooks enter a tenant-scoped review queue. Users generate/edit a draft and explicitly approve publishing to the original public comment. Concurrent publishing is claimed once; uncertain transport results require review. | Mocked provider requests and ingestion tests. Meta grants/webhook configuration remain necessary. |
| R16: spoken inbox | An opt-in browser control announces the sender and asks whether to read the message. Read fetches the full message; Dismiss stops speech. | Browser API tests. The inbox must be open and the browser must support speech synthesis. This does not add background mobile push speech. |
| R17: voice replies | Facebook/Instagram composer records audio, previews it and sends only after confirmation. The server validates/converts recordings to MP3. Private files are exposed to providers through ten-minute signed links. | Offline privacy and workflow tests. Production image includes FFmpeg; actual Meta playback requires live verification. |
| R18: Facebook publishing | Correct connection identifier, publishing/comment OAuth scopes, comment webhook subscription, and real photo posts with captions. | OAuth/request tests. Publish rights must be granted by Meta. |
| R19: Instagram publishing | Instagram Login-compatible API host, media/comment scopes, token renewal and photo upload from the composer. Webhook signatures use the Instagram app secret independently of Facebook. Missing media produces an actionable error. | Mocked create-container/publish and webhook-signature tests. Professional-account access and approved permissions required. |
| R20: Threads | Publishing scope, current OAuth host, real profile lookup, long-lived token exchange and renewal before expiry. | OAuth-through-publish request tests. Expired/revoked grants still need reconnecting. |
| R21: Snapchat | Public Profile selection with provider access validation, token refresh, encrypted JPEG upload and Story publication. | Mocked profile/upload/publish contracts, including encryption round-trip. Allowlisting and publishing authorization remain external. |
| R22: platform birthday greetings | Normal profile `date_of_birth` plus legacy fields; owner email and SMS with independent receipts and local-date deduplication. | Offline receipt, retry and overlapping-run tests. Actual email/SMS providers must be configured. |
| R23: business birthday greetings | Business sender/name, customer email and SMS, opt-outs, channel toggles and editable template in Profile > Notifications. | Business sender/receipt and API validation tests. SMS permissions and sender identity remain enforced. |
| R28: parallel call campaigns | Tenant-scoped queues for up to 500 recipients; configurable concurrency under a server cap; consent confirmation, cancellation of remaining recipients, quiet-hours deferral, account/subscription checks and uncertain-start review. | Offline queue/concurrency tests. Default concurrency is five; this is not certification of 500 live concurrent calls. |
| Scheduled social publishing | Beat dispatches due posts into their existing library entry. Atomic claims prevent overlapping dispatch. Subscription checks apply at dispatch. | Offline scheduling/deduplication tests. A worker and exactly one Beat scheduler are required. |
| R29: safer updates | Build before replacing services; refuse rollout while persisted calls are active or the check fails; persistent worker/media volumes; restricted upload permissions. | Source/configuration validation. A quiet deployment window is still required; the check is not a race-free zero-downtime guarantee. |
| R26-R31: capacity/recovery preparation | Read-only staging load runner, optional API/voice split topology, encrypted backup and isolated restore-drill scripts. | No cloud resources provisioned or production-scale workload/restore executed. Cross-replica inbox fan-out and full multi-region failover are not implemented by this topology. |

## Credential setup

Use [CREDENTIALS_AND_RELEASE_READINESS.md](CREDENTIALS_AND_RELEASE_READINESS.md) for backend variables, callbacks, grants, worker configuration and live acceptance steps. No actual secret values were added or changed.

Adding server credentials enables connection flows. Each business must then authorize its account/assets. Existing accounts must reconnect to grant the new scopes. Provider review, account activation, funded API usage and public HTTPS callbacks cannot be replaced by source changes.

## Remaining external or infrastructure work

- Restore API credits and verify inbound/outbound speech, booking outcomes, summary SMS and carrier delivery in the required languages/industries.
- Complete Meta app permissions and account authorization; obtain Snapchat Public Profile API access. Test real posts, comments, message playback and delivery.
- Measure representative staging traffic and Stripe test-mode payment/webhook workloads. The GET load runner does not prove the client's large user/payment capacity targets.
- Provision and validate the agreed multi-region AWS architecture, data/media strategy, regional routing, cross-replica inbox events and recovery. The optional same-host topology is preparation, not that architecture.
- Complete Apple developer invitation, signed build, TestFlight and App Store submission with the mobile developer.
- Verify Azure reactivation, actual Telnyx invoice/usage, the earlier eight-item/17-item sheets and client acceptance. These are not established by this checkout.

## Validation

| Check | Observed result |
|---|---|
| Full backend suite, excluding `test_realtime_live` | **1,089 passed, 1 deselected**, 697.06 seconds. |
| Final focused backend rerun after the last changes | **62 passed**, 33.46 seconds. Includes the completion workflows, Meta connection/send tests, database lifecycle and Realtime/classic receptionist tests. |
| Final Instagram signing-secret fix and affected webhooks | **64 passed**, 20.17 seconds. Includes the completion workflows, Instagram Login, Meta webhook and general webhook regressions. |
| Additional provider-failure focused run | **73 passed**, 46.49 seconds, including OpenAI failure handling and tool idempotency. These overlap the suites above and are not additional unique-test counts. |
| Website | **46 passed across 14 files**; production build passed in 5.40 seconds. Both ran with external networking blocked. |
| Repository security guard | Passed. Its own regression suite: **4 passed**. This is a repository check, not a host penetration test or cloud security certification. |
| Static checks | Backend Python syntax, Compose YAML parsing and `git diff --check` passed. |

The first full backend run found one outdated assertion that excluded the newly required Facebook comment-feed subscription. The assertion now checks the complete expected subscription set; the next full run passed. Tests use offline provider boundaries; no real calls, SMS, emails, payments or social posts were sent.

Automatic review blocked ordinary website commands after an unidentified external HTTP attempt. The successful final runs used a scratch-only Node harness that blocked HTTP, fetch, socket/UDP traffic and shell execution. This harness is not application code and does not relax production safeguards.

Docker deployment, Bash script execution, real FFmpeg conversion and backup/restore were not executed. Local Git Bash could not initialize its MSYS process namespace in the restricted environment. Validate those operational scripts on the Linux staging host before using them in production.

No deployment, commit or push was performed.
