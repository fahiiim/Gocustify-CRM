# GoCustify workflow and code review

Date: 5 December 2026. Review baseline: `31aac1c5bd4e8e9cef1198752a766520077d9448`. No commits, pushes or deployment changes were made.

## Coverage and limits

The repository inventory covered 1,140 tracked files and 922 source/configuration files, approximately 215,000 lines. Python syntax and JavaScript/JSX parsing were checked; the inventory identified 478 route declarations. Generated dependencies and built bundles were not reviewed as authored source. The calling, booking, messaging, provisioning, billing, authorization and delivery paths received deeper review and isolated probes.

This is broad static coverage plus targeted execution, not a claim that every line or external integration has been manually verified. No production database or external provider account was inspected. Older documentation contains superseded architecture, test totals and completion claims; current code takes precedence.

## Application map

| Application | Responsibility | Important boundary |
|---|---|---|
| `Mabdel Backend` | FastAPI API, MongoDB services, Redis/Celery jobs, provider adapters, call media | Shared source of authentication, tenant isolation and business actions for all clients |
| `Mabdel Website` | Owner/customer CRM, calls, inbox, calendar, invoices, integrations, receptionist settings | React/Vite client; browser state cannot substitute for backend authorization |
| `madbel-dashboard` | Internal administrative and owner/manager views | Same backend; source supports a static mode, but the inspected local build was configured for live API mode |
| `madbel-mobile` | Expo/React Native client and mobile calling interfaces | Shares backend features but requires separate native-device acceptance |

`SmartFlowService` composes domain services derived from `SmartFlowBase`; base mixins contain shared serialization, delivery, contact resolution, permissions and integration behavior. Changes to a mixin can affect several workflows, making failure-path tests important.

## Call workflow

```mermaid
flowchart TD
  A["Inbound call webhook"] --> B{"Available browser recipient?"}
  B -->|Yes| C["Ring separate browser leg"]
  C -->|Accepted| D["Bridge to team member"]
  C -->|Timeout| E["Check AI answer permission"]
  C -->|Rejected| F["End call"]
  B -->|No| E
  E -->|Approval required| G["Save approval request"]
  E -->|Allowed| H["Prewarm AI and answer"]
  H --> I["Media stream and language greeting"]
  I --> J["Conversation and tool request"]
  J --> K{"Capability and caller confirmation"}
  K -->|Allowed| L["Calendar, CRM or invoice action"]
  K -->|Needs approval| G
  L --> M["Persist action and delivery result"]
  M --> J
  J -->|Call ended| N["Summary and call history"]
```

The carrier SDK must not block the async event loop. A successful calendar operation and a successful SMS are different states. Tool output must preserve failures and approval requirements so the model cannot correctly interpret a failed reschedule as completed. Provider acceptance must remain distinct from final delivery.

Live AI sessions and pending browser legs are process-local dictionaries. The current single-worker deployment assumption matters: adding workers or instances without shared routing/session ownership can misroute media or ring callbacks. That architecture was not replaced in this patch.

## Other main workflows

- **Onboarding and subscription:** signup/verification or Stripe checkout creates access; subscription gates control features; the organization receives a shared business number. The number-order claim now protects concurrent and uncertain orders. Subscription authorization has separate findings below.
- **Unified inbox:** provider webhook or team action resolves a business/contact/conversation, persists a message, sends through the chosen adapter and publishes realtime updates. Retry state must follow durable writes; an acknowledged event is not itself evidence the message was saved.
- **Calendar:** business timezone, hours, exceptions, provider, location and service duration determine availability. Calendar changes use adapters and approval policies; appointment history and customer notifications are separate records.
- **Invoices:** an issued business-owned invoice establishes the amount. Stripe Connect routes payment to the business. The receptionist looks up a caller's actual open balance, obtains agreement, creates/reuses a checkout link and records its outbound SMS. Only a paid Stripe checkout event closes the invoice in the changed webhook path.
- **Social posts and integrations:** credential connection, content creation and scheduled status are separate from actual provider publication. A stored scheduled record alone cannot establish that a post will be published.
- **Background jobs:** reminders, expiry/birthday handling and synchronization depend on configured workers and beat scheduling. Their presence in code is not evidence that production workers are healthy.

## Separate findings still open

These findings were reproduced against isolated in-memory records and mocked provider calls during the initial review, or directly identified in source. They are outside the client-call patch. Do not use the local test pass as a security approval.

| Priority | Finding | Evidence / consequence |
|---|---|---|
| Critical | Special-case public signup can replace an existing account's password with an embedded value | `app/api/v1/auth_routes.py`, subscription-signup special branch. An isolated existing account's password hash changed without its original password. Related special-case login/verification behavior also needs removal or redesign. No credential literal is reproduced here. |
| High | Authenticated call actions can address another business's call identifier | `app/api/v1/endpoints/calls.py`, `call_action`. A caller with its own calls permission reached the mocked hangup adapter for a foreign tenant call through HTTP. The new contact-lookup scoping does not fix this action endpoint. |
| High | Legacy compatibility routes bypass corresponding module permissions | `app/api/compat_routes.py`: the isolated `/api/contacts` route returned 200 where the normal guarded contact route returned 403 for the same permission-limited user. |
| High | Subscription activation can become active without verified payment | Mounted `app/api/v1/endpoints/subscription.py` activation path. An isolated expired owner became active without a Stripe-confirmed payment. Historical documentation calling this router unreachable is stale. |
| High | Inbound email retry can be discarded after failed processing | `app/services/email_domain/inbound_service.py` marks an event processed before downstream persistence. A simulated transient failure left zero messages; the retry was classified duplicate. The webhook also acknowledges caught processing errors. |
| Medium | Subscription inheritance may use the assigning manager rather than the organization owner | `app/dependencies.py` and subscription-state resolution. An isolated staff member inherited an active manager state despite the actual owner being expired. |
| Medium | Feature gate rejects a higher enterprise tier for a growth feature | `require_plan_feature` in `app/dependencies.py`; isolated enterprise state was rejected by the growth requirement. Tier ordering needs a consistent policy. |
| Medium | Attachment validation can raise `NameError` | `ConversationService.store_message_attachment` invalid-type path. The isolated unsupported upload raised a runtime error instead of the intended validation result. |
| Medium | Social scheduling can accept a post without a connected destination | `app/services/social_posts_service.py`. The isolated request stored a scheduled result without a connected account; delivery/worker guarantees need verification. |
| Medium | Mobile/frontend quality debt remains | Website baseline lint has 57 errors/13 warnings; dashboard baseline has 5 errors/4 warnings. Mobile review identified undefined translation variables and hook-order risks. Mobile lint with the Website config also produces irrelevant global/config errors and should not be treated as a valid mobile lint total. |

Suggested order for the separate follow-up: remove public authentication bypasses; enforce tenant and module permissions on all action/compatibility routes; centralize paid subscription verification/inheritance; make inbound ingestion retry-safe; then address scheduling delivery and UI quality debt.

## Client fixes and verification

`CLIENT_CALL_REVIEW_2026-12-05.md` maps each screenshot item to code behavior, local tests and remaining deployment acceptance. It also reconciles the eight historical punch-list topics without assuming their old completion status is current.

Baseline observations before the client fixes: Website 30 tests passed and production build/bundle checks passed; dashboard build passed; mobile's available Node tests passed 10 checks. Initial backend baseline was 939 passed, nine environment-related failures and one deselected. Five failures depended on real DNS despite the offline guard; four media-upload tests hit Windows temporary-path limits. DNS validation tests now use controlled records, and short temporary paths are used for the final run.

No before/after real-call timing or carrier-delivery comparison can be reported from these local checks. The new nonblocking answer test proves another call can progress while a slow SDK call runs; production timing must be measured after deployment using real test destinations.

Final verification: the full backend run passed 987 tests and skipped the opt-in live OpenAI test. The final dealership/disposition adjustment passed a separate 49-test regression; the broader focused calling acceptance passed 58 tests with normal password hashing. The Website passed 32 tests, its production build and bundle-size check. Changed frontend files introduced no lint diagnostics. The full run used a test-process-only lower bcrypt work factor and a sandbox event-loop adapter; neither changes production code. See the client review for details and remaining deployment checks.
