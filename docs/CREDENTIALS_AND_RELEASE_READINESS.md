# Credentials and release readiness

No provider credentials are embedded in these changes. Configure the backend's existing `.env`/secret store; restart API, worker and beat after changes. Do not put these values in Vite/Expo public environment variables.

Set a private, randomly generated `SECRET_KEY` and persistent `OAUTH_TOKEN_ENCRYPTION_KEY` before production use. Keep the encryption key across restarts and deployments so saved account connections remain decryptable. Private voice links refuse the development signing-key default. `PUBLIC_BACKEND_URL` must be the reachable HTTPS backend address; provider callbacks and media fetches cannot use localhost.

## Provider setup

| Provider | Backend settings and required external setup |
|---|---|
| OpenAI | `OPENAI_API_KEY`, a supported `OPENAI_MODEL`, API billing credits and Realtime/model access. A ChatGPT subscription does not establish API credit. Both classic and Realtime calls use the configured business tools. |
| Facebook | `META_CLIENT_ID`, `META_CLIENT_SECRET`, `META_WEBHOOK_VERIFY_TOKEN`, `META_GRAPH_VERSION`. Configure `/api/v1/smartflow/integrations/facebook_messenger/oauth/callback` and the matching `/webhook` URL under `PUBLIC_BACKEND_URL`. Obtain Page messaging, post and comment permissions through Meta review. Connect the actual Page in Integrations. |
| Instagram | `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET`, `META_WEBHOOK_VERIFY_TOKEN`; professional account using Instagram Login. Configure `/api/v1/smartflow/integrations/instagram/oauth/callback` and `/webhook`. Grant `instagram_business_basic`, `instagram_business_manage_messages`, `instagram_business_content_publish`, `instagram_business_manage_comments`. |
| Threads | `THREADS_APP_ID`, `THREADS_APP_SECRET`; callback `/api/v1/smartflow/integrations/threads/oauth/callback`. Grant `threads_basic`, `threads_content_publish`, `threads_read_replies`, `threads_manage_replies`. |
| Snapchat | `SNAPCHAT_CLIENT_ID`, `SNAPCHAT_CLIENT_SECRET`, a linked/authorized Public Profile and Public Profile API access. Story publishing uses uploaded JPEGs and encrypted multipart uploads. Messaging separately requires Snapchat's allowlist and conversation metadata. |
| Telnyx | `TELNYX_API_KEY`, `TELNYX_VOICE_APPLICATION_ID`, `TELNYX_PHONE_NUMBER`, `TELNYX_MESSAGING_PROFILE_ID`, valid webhook/public-key settings. Configure the voice/SMS callbacks in the Telnyx application. Number capabilities, destination permissions, account balance and carrier restrictions still apply. |
| Business email | Existing verified domain, SMTP/Resend or connected Microsoft/Zoho configuration. Birthday emails use the configured business sender when available and the business display name with the platform fallback. |
| Microsoft | Reactivate the Azure tenant/app, configure the existing Microsoft client settings and callback, then reconnect with Mail.Send and calendar access. |

New OAuth scopes require reconnecting an existing account; changing server keys alone does not update old grants. Meta App Review, account roles/asset access and public HTTPS callback reachability remain necessary. The read-only `/api/v1/smartflow/integrations/readiness` endpoint reports credential presence, never secret values; presence is not a successful provider test.

Instagram notification signatures use `INSTAGRAM_APP_SECRET`; Facebook and official WhatsApp notifications use `META_CLIENT_SECRET`. Set each secret to the value for the app that owns that callback. The common webhook verification token is a separate setting and is not the signing secret.

Threads uses the documented Threads OAuth host, fetches the real profile ID, exchanges the initial token for a long-lived token and renews an unexpired token near expiry when publishing. An expired or revoked grant requires reconnecting. For Snapchat, authorize Public Profile access as well as Marketing API access, then use Create Post > Snapchat publishing profile to save the actual Public Profile ID from Snap Business Manager. The server verifies authorized profile access before saving it and refreshes OAuth tokens when needed. Snapchat's app allowlisting and permission to publish remain external prerequisites.

## Product paths

- Profile → Notifications: birthday channels and message template (`{name}`, `{business}`). Customer opt-outs and SMS action permissions are respected. Receipts are independent for each channel, with a local-date claim preventing overlapping worker runs from duplicating messages.
- Create Post: upload a JPEG for Instagram/Threads/Snapchat, select connected platforms and publish. Scheduled posts run through Celery Beat. Interrupted publishing is held for manual review, not blindly replayed.
- Create Post → Social comment replies: receive public comments via webhooks, generate an AI draft, edit, and explicitly approve publication to the original comment. Comments do not trigger unsolicited DMs.
- Unified Inbox: opt into spoken announcements, choose Read message to hear the content, or dismiss. Dictation produces text; Record a voice message records audio for Facebook/Instagram, offers playback and sends only after Send. Recordings are private; providers receive a signed ten-minute fetch URL. FFmpeg is included in the production image.
- Calls → Parallel call campaigns: up to 500 unique international numbers, recipient-consent confirmation, shared business caller ID, stop-remaining queue control. `CALL_CAMPAIGN_MAX_CONCURRENCY` defaults to 5 and may be raised up to 500 only within actual carrier/channel capacity. Unknown call starts require call-history review and are not automatically redialed. Worker and Beat must be running.

## Deployment, capacity and recovery

The opt-in `deploy/compose.scaled.yml` topology separates stateless API replicas from the single live-voice session owner. `deploy/nginx.scaled.conf` keeps voice callbacks and media streams on that owner. Start with a tested image tag for both `API_RELEASE_TAG` and `VOICE_RELEASE_TAG`:

```sh
docker compose -f deploy/compose.scaled.yml build api
docker compose -f deploy/compose.scaled.yml up -d --scale api=4
```

TLS remains on the host proxy. Keep Redis and database services private. Set the normal Redis broker/cache settings to the service hostnames. Shared inbox WebSockets also have process-local hubs: clients retain REST reconciliation, but full cross-replica event fan-out must be provided before promising instantaneous updates across all replicas. This topology is opt-in, not an automatic production replacement.

Update stateless API replicas independently from voice; do not restart the voice owner during active calls. Rolling out a new voice version needs a quiet/drain window. Do not spread voice webhook/media requests randomly across independent processes. Four replicas do not prove a 100,000-user or 2,000-payment capacity claim.

Run the read-only workload runner against staging using representative accounts and datasets:

```sh
cd 'Mabdel Backend'
python scripts/load_test.py --base-url https://STAGING_HOST --requests 20000 --concurrency 100 --path /health --path /api/v1/smartflow/contacts --token-file TEST_TOKENS_FILE --output load-results.json
```

Increase load progressively while monitoring errors, p95/p99, CPU/memory, database connections, queues and provider limits. Repeat with 2,000 concurrency only on capacity-appropriate staging. Payment concurrency acceptance must use Stripe test mode and application transaction/webhook flows; the GET runner deliberately does not charge cards or make phone calls.

Five-region production provisioning requires AWS account access, region/VPC/subnet/DNS/certificate choices, a shared data/media strategy, independent failure testing and measured operating costs. No AWS resource has been created by these local changes. There is no evidence yet of a successful production-scale load test or seamless active-call regional failover.

`deploy/backup_data.sh` provides encrypted database/media backup to a private, versioned, KMS-protected S3 bucket. Use a least-privilege IAM role. Configure scheduling/retention in the hosting account and test restore into an isolated database and media directory before considering recovery accepted. Never perform a first restore over production. MongoDB Atlas managed backup settings must also be verified in that account.

## Apple and client handover

In App Store Connect → Users and Access, the account owner invites the actual mobile developer's email with the minimum required app access. The project cannot invent that email or accept the invitation. Configure the Apple team, bundle identifier, App Store listing, signing and privacy declarations with the mobile developer. On the Mac build host, validate the app, create a signed release build, test through TestFlight and submit. Backend readiness and Apple approval are separate checks; neither has a guaranteed review duration.

The Telnyx $33 charge needs the actual invoice/usage record. The earlier eight-item/17-item external sheets and the client's weekend acceptance require their own traceable sign-off. No code change can prove a billing explanation, account approval or handover that has not occurred.

## Acceptance after credentials are available

1. Verify OAuth connection and requested grants for each real account.
2. Publish an uploaded photo and verify the resulting post on each target platform.
3. Receive a real post comment, review a draft, approve once and verify a public reply rather than a DM.
4. Receive text/audio in the shared inbox; test spoken announcements, dictation and recorded voice delivery.
5. Place inbound/outbound calls in the required languages and industries, including provider off-days and dealer test-drive/MMS workflows.
6. Verify actual birthday email/SMS receipts and business sender identity; test opt-outs and delivery retries.
7. Run controlled campaigns and confirm concurrency, quiet-hours deferral, stop behavior and summary SMS.
8. Complete measured staging load tests, security/hosting checks, backup restore drill and mobile release acceptance.

Offline regression tests establish application behavior and request contracts. They cannot certify provider approval, real carrier delivery, funded AI access, cloud capacity or App Store acceptance.
