# Receptionist PDF and call reliability review

Date: 7 December 2026. Changes are local and uncommitted. Nothing was pushed or deployed.

## Source and review limits

Source: **GoCustify AI Receptionist — Final Developer Implementation Task (1).pdf**, 220 pages. SHA-256: `0b5342dd802c879a11e87a27e789bddcb7a43152b4a9e0619c4883f4ead5a822`.

All pages were extracted and rendered. Highlight geometry was extracted separately because the red/green marks are baked into PDF drawing operations, not PDF annotations. Selected boundary pages were visually checked against the extracted colored text. Plain-text extraction alone would misread the client's scope.

This patch reviews the affected call, settings, industry, provider, calendar, simulator, and notification paths. It is not certification that every paragraph of the PDF or every file in all four applications has passed end-to-end acceptance. Live carrier delivery, production logs, and connected customer calendars remain outside the local test environment.

## Corrected defects

| Area | Before | Result |
|---|---|---|
| Carrier media route | Encoded `/` in a Call Control ID was decoded before route matching; the stream never reached its handler | A path converter accepts the full ID; unknown IDs still receive policy refusal |
| Call controls and transcripts | Encoded IDs failed on REST paths too; call actions lacked a call-ownership check, and guest transcripts bypassed it | Accept encoded IDs and require organization ownership before provider actions or transcript disclosure |
| Unanswered browser calls | `no_answer` was treated as an explicit rejection | Both `timeout` and `no_answer` invoke the permission-checked AI fallback; explicit rejection still ends the original call |
| Outbound startup | Prewarming after starting carrier streaming could replace an agent already serving the stream | Prewarm before streaming; check for an existing agent before and after asynchronous engine selection |
| Realtime startup | Business-context/session preparation had no overall deadline; a failed prewarm could be retried while the caller waited | Eight-second total setup deadline, failed socket closure, and one connection attempt per prepared agent before classic fallback |
| Hours editor | Opening choices only 7–10 AM; closing choices only 4–8 PM | All start hours 0–23 and closing hours 1–24, including next-day midnight |
| Hours save | Hours API errors were swallowed and a success message still appeared | Surface the error and retain the editor; use the server response on success |
| Hours-only edits | Saving hours also rewrote profile and website fields | Update those fields only if they changed; do not insert a sample phone or an invented business name |
| Industry coverage | Apartment Complex and Consulting Firm were missing | Retained industries restored in backend vocabulary, presets, and both frontend pickers |
| Industry aliases | Broad `car`/`auto` matching classified Carpenter and removed Auto Repair as dealerships | Require a dealership-specific alias |
| Healthcare insurance | Wellness was incorrectly included in the human provider-insurance module | Restrict it to Dental Clinic, Medical Clinic, and Chiropractor |
| Insurance configuration | The master page had an incomplete insurance editor | Reuse the shared editor for acceptance, network status, aliases, notes, verification, effective dates, and enabled status |
| Business defaults | Template staff, accepted insurance, practice areas, fees, service areas, routes, and test results could appear as real configuration | Preserve empty saved lists and actual provider/appointment-type records; display configured industry facts instead of demonstration values |
| Booking services | Master-page services were stored only as display settings | Service CRUD uses the appointment-type API consumed by the calendar, including duration and eligible provider IDs |
| Service pricing | A visible service price was not saved on its calendar appointment type | Store the owner's price and include it in AI instructions only when the pricing capability permits it |
| Staff changes | Failed writes still added/edited/deleted staff in the browser | Await the provider API and show failures before changing the displayed roster |
| Capability controls | Master-page toggles were local state and absent from the save contract | Both settings views use the actual `ai_capabilities` contract; the master-page save persists changes |
| Test results | The frontend installed a successful example on page load; the backend fabricated insurance acceptance/available times after an AI error | Empty initial diagnostics, explicit preview labels, no fabricated fallback response, HTTP 503 on failed/empty turns |
| Settings load | Failed requests could expose a writable form of defaults | Block editing and offer retry until actual settings load |

The real ASGI route regression initially produced **3 failures and 1 pass**. After the route fix, slash-containing known IDs receive a greeting, and slash-containing unknown IDs are refused by the handler. This is a reproduced code defect, not proof that every reported production call failed for that reason.

The eight-second limit covers Realtime session setup. It is not a promise that a caller will hear audio within eight seconds; carrier setup and classic fallback speech synthesis also take time.

## PDF scope decisions

| PDF pages | Marking / requirement | Treatment |
|---|---|---|
| 1–12 | One source of business truth; natural intent recognition; optional custom phrases | Existing Realtime briefing/tool flow retained. Master-page demo data and empty-list replacement corrected. Default industry is generic rather than an assumed dental clinic |
| 13–14 | Red basic-identification examples; retained sensitive billing/payment verification | Do not remove verification from account/billing/payment operations |
| 15–28 | Core intents, contact matching, brief messages, transfer, calendar action results | Existing action/appointment/workflow services retained and regression-tested; no fabricated success in the simulator |
| 20–21 | General contact `Company` is red; conditional industry information remains | No universal company question added. Existing CRM fields are not globally deleted |
| 29 | Three permission-state labels are red; action permissions and server enforcement remain | Replace the three-choice frontend selector with enable/disable controls; preserve backend approval processing and existing review states unless an owner edits that capability |
| 30 | Old estimate/vehicle-ready/order-ready follow-up examples red | No new automatic outbound follow-ups added from those examples. Retained industry quote/status vocabulary is not globally deleted |
| 31–34 | Secure payment links and recording disclosure retained; recording/transcription toggles, retention control, and old generic consent block red | Remove those owner controls from the master page. Preserve recording disclosure, backend policy, and the later replacement contact-level opt-out rules |
| 35–38 | Authoritative business facts; insurance limited to three provider types | Remove invented frontend facts and correct insurance eligibility. Recognition still does not imply acceptance |
| 39–49 | Payer recognition and business-specific acceptance/network data | Retain configured payer handling and the retained payer tables. Red duplicate program-category lists do not justify deleting canonical payer entries repeated in retained tables |
| 50–71 | Dental, medical, chiropractic workflows; red referral intent entries | Existing removed referral vocabulary stays removed; booking, verification, medical safety, and appointment/provider paths remain |
| 71–79 | Wellness is retained even though not in the early picklist | Keep Wellness as an industry; do not attach the human provider-insurance module to it |
| 80–98 | Law workflows; red Adoption, Insurance Dispute, Creditor Debt Collection entries | Existing removals retained. Do not delete unhighlighted law safety rules or the next industry's introduction |
| 98–102 | Real estate retained | Existing real-estate template remains |
| 103–122 | Home services retained; Appliance Repair and Handyman blocks red | Existing removed blocks stay removed. Remove invented dispatch prices, ZIPs, and radius from the UI |
| 123–130 | Restaurant, Auto Repair, Fitness/Gym, Retail sections red | These dedicated templates remain removed; Auto Repair no longer aliases into Car Dealership |
| 131–143 | Accounting retained; Insurance Agency starts partway through 143 | Keep accounting and its professional-advice restrictions. Remove invented accounting deadlines/portal assertions from the UI |
| 143–145 | Insurance Agency section red | Dedicated agency template remains removed |
| 146–158 | Car Dealer retained: inventory, test drives, confirmed facts, secure follow-up | Existing inventory/test-drive services retained; UI no longer invents test-drive policies |
| 159–172 | Veterinary retained, clinical matters routed to staff | Keep veterinary vocabulary and safety. Do not seed sample pet-insurance acceptance into the account |
| 173–174 | Photography section red; Consulting begins unhighlighted on 174 | Keep photography removed and restore Consulting Firm separately |
| 174–186 | Consulting specialties, consultations, proposals, projects, documents, professional boundaries | Add retained consulting vocabulary/safety rules and an empty business-data preset; existing generic request/routing/booking tools remain the action layer |
| 187–196 | Other/Custom retained | Generic fallback remains usable without choosing a medical industry |
| 197–207 | Emergency classification, uncertainty, backend failure, retry/idempotency, privacy, natural voice | Existing tool safeguards retained. Call setup deadline and route fixes added; actual acoustic/latency acceptance needs real calls |
| 208–217 | Call reporting and negative QA; opt-outs and approval/failure scenarios retained | Existing regression suites cover these paths locally. Passing mocks do not certify production integrations |
| 217–220 | Acceptance text at the top of 217 remains; Salon/Spa section below is red | Keep the acceptance requirements; dedicated salon template remains removed |

Red marks appear on pages: 5, 13, 20, 27, 29, 30, 32, 33, 34, 37, 38, 45, 46, 49, 57, 63, 86, 89, 91, 92, 93, 103, 113, 114, 123–130, 143–145, 173–174, 217–220.

## Account and live verification

The user confirmed that the signed-in **Shovon Roy** account with profile alias **betupia.group.owner.t8uv@mabdel.ai** is the account originally registered as **shovonroy2003@gmail.com**.

The original live schedule was Monday–Friday, 9 AM–5 PM. After the user resumed the work, the confirmed account was changed through **Profile → Account Settings → Business hours** to **Monday–Sunday, 00:00–24:00**. A full page reload showed the saved midnight-to-midnight values and all seven day buttons enabled. **The live 24/7 update is complete.** No other account was changed.

The saved setting uses opening hour `0` and closing hour `24` in the account's existing timezone. There were no closed dates or daily breaks. The existing Profile → Account Settings editor supported the full range; the main receptionist editor requires this patch to expose midnight. The hours update did not deploy the code fixes.

No billable calls, SMS, number purchases, or live payment actions were performed. The production inbound-drop and 33-second-silence reports still need verification against carrier/application logs and a real call after deployment. Local changes do not repair the deployed site until the owner deploys them.

## Validation

| Check | Result |
|---|---|
| Full backend suite, excluding the opt-in live Realtime test | **1,007 passed, 1 deselected**, 706.06 seconds |
| Final targeted call startup, organization-number routing, call APIs, and history suite after the last ownership/transcript changes | **47 passed**, 22.67 seconds |
| Website suite | **43 passed**, 13 files |
| Website production build | **Passed**, 9.10 seconds on the final build |
| Repository security guard | **Passed** |
| Git whitespace check | **Passed** |
| Live hours persistence | **Verified after reload** |
| Real inbound/outbound carrier call and acoustic latency | **Not verified**; local code is not deployed |

The focused suites overlap the full suite; do not add their counts as unique tests. The full run completed before the final call-control/transcript guard edits; all directly affected call suites were rerun afterward. Tests use mocked MongoDB and explicit provider doubles with external network access blocked. Local production environment settings are excluded from the CI-style backend run. A test-only Windows event-loop adapter works around the sandbox's unavailable socketpair; production application code does not use it.

Platform owner/Super Admin sign-in: **https://admin.gocustify.com/sign-in**. The account must have the `super_admin` role. The dashboard routes and deployment configuration identify this host as the platform-operator dashboard; `owner.gocustify.com` is the business owner/manager host.

No commit, push, or deployment was performed.
