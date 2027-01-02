# Phase 18: canonical consolidation (13 October 2026)

**Integration policy:** This branch is the single candidate integration tree. Do not independently merge PRs #478, #479, #480, #481, #482, or the large donor PR #472. The final production decision must use exact-HEAD CI and real user-journey evidence. This document records provenance; it is not a release claim.

## Exact ancestry and selection

- Main base: `688b9036828de59dd9dd6c23c65c01c1dda2c7e0`.
- Commercial code: #478 -> #479 -> #481; #481 is a strict descendant of #479, itself a descendant of #478. Preserve one canonical Lead/Customer/Program/Order/Invoice/PSP evidence route. No alternative CRM, ledger, payment authority or new decision brain.
- SQLite + CI: select #480 as canonical, because it probes the idle reaper read-only using a **closed connection**, safely retries only the pre-transaction BEGIN IMMEDIATE under contention, and shards the entire business-critical test suite. #482 contains a competing reaper implementation; do not overwrite #480 with it. Preserve its independent fail-closed shard regression test, adjusted for the selected 16-files/shard bound.
- #472: never merge all 368 commits/141 files as a unit. Its source inventory is retained as `config/phase18_clientplatform_absorption_manifest.json`, with claim provenance preserved and all statuses capped at `mapped` until independent production proof. Missing evidence files are explicitly recorded rather than invented. The architecture manifest lock is retained.

## Authority and truth boundaries

The browser owner issues requests against authenticated, tenant/business-scoped routes. Lead/Customer/Program registries and canonical invoice/order stores own state. Checkout binding is **not settlement**. PSP status is not merchant settlement without authoritative reconciliation. Provider acceptance is **not recipient delivery**. Program enrollment is **not learner completion**. Execution must follow the existing approved Policy/ActionIntent/Execution owners; no second execution pathway, donor runtime import, invented money state, or hidden user data transfer.

## Explicit release blockers

- Real PSP merchant integration and signed webhook + independent settlement/reversal evidence.
- Production durable order backend and PostgreSQL/restart/idempotency tests under multi-worker load.
- Live provider fulfillment, entitlement, provider delivery acknowledgment, outcome and attribution propagation.
- Browser E2E on integrated exact HEAD with authenticated owner journey; no green-check inference from unit tests alone.
- The unreconciled donor slices captured in the conservative registry; no ClientPlatform retirement yet.
- Exact HEAD full/architectural CI and queue soak after integration; stale green parent PR checks are insufficient.

## Traceability

GitHub PRs: [#478](https://github.com/mailsvb2-bot/businesaios/pull/478), [#479](https://github.com/mailsvb2-bot/businesaios/pull/479), [#480](https://github.com/mailsvb2-bot/businesaios/pull/480), [#481](https://github.com/mailsvb2-bot/businesaios/pull/481), [#482](https://github.com/mailsvb2-bot/businesaios/pull/482), [#472](https://github.com/mailsvb2-bot/businesaios/pull/472).

No historical donor code or donor table is silently imported by this integration.


## Phase 18 follow-on block: canonical paid program authorization

Integration candidate adds one evidence-driven read model, not a second
entitlement/payment state machine:

1. The authenticated sales desk selects a real Lead, published paid Program,
   and canonical catalog Offer. OrderStore and InvoiceRegistry own immutable
   order/price identity; retry keeps the original order idempotency identity.
2. A trusted server PSP adapter may issue a bound HTTPS checkout. The checkout
   is durable provider binding, **not** payment or customer entitlement.
3. The owner-only `POST /business-workspace/commercial/orders/{order_id}/reconcile`
   accepts no claimed money fields; the server-held PSP verifier alone may post
   financial evidence through `CommercialSettlementReconciler` into the one
   InvoiceRegistry. Without a configured verifier, this API is **503**.
4. `InvoiceRegistry.has_verified_commercial_settlement` requires one whole
   PAID invoice from exactly one canonical verified PSP payment fact bound to
   the checkout provider and external reference. Manual PAID, mixed partial
   financial entries, replay mismatches, and CREDITED invoices grant no access.
   The same provider amount cannot be applied to an unrelated pre-paid balance.
5. `CanonicalPaidProgramAccess` derives rights on every access from the
   existing OrderStore, Program, invoice, checkout, and an injected independent
   reversal authority. It records no grant. A missing or unhealthy authority
   denies access. The program owner rechecks at enrollment, lesson send-plan
   preparation and server-verified provider acceptance.
6. Browser proof extends the exact source-locked, five-engine/mobile test
   matrix with pending and verified reconciliation, transaction retry, and
   stale checkout link rejection. Python integration proof covers paid
   enrollment, repeated PSP evidence, same-owner restart/reload, cross-business
   attempts, manual/mixed payments, credited invoices, and reversal loss.

### Production boundary: explicitly NOT closed

Production `register_public_api_routes` accepts the PSP adapter, settlement
verifier, reversal reader and merchant identity only as a **complete trusted
server-side configuration**. They are **not** automatically synthesized from a
browser payment, fake webhook, global secret, or test double. Current deployment
does not supply this quartet: checkout, settlement and paid enrollment therefore
remain fail-closed. Live merchant setup, security-governed outward PSP calls,
signed ingress and independent provider reconciliation/chargebacks, real
recipient delivery, PostgreSQL multi-worker verification, plus ClientPlatform
migration parity/cutover are required before either this slice or Phase 18
can be called production complete. Passing isolated browser fixtures is not
proof of external payment or delivery.

The five-browser release verdict fixture was extended to match the fifth
scenario rather than relaxing artifact integrity checks or suppressing CI.


## Next Phase 18 capability: owner-consented audited SUPPORT diagnostic access

The donor manifest slice `support.audited_access_session` is now **mapped**
to the existing BusinessAIOS SUPPORT authentication, `SupportCaseRegistry`
and **one** `EventFactLifecycleWriter`, not a new support database, owner or
independent privilege elevation mechanism.

End-to-end route:

- Business OWNER creates a scoped support case; an explicitly issued
  SUPPORT-only API key claims it through normal case lifecycle CAS.
- OWNER inspects the exact case, chooses 5/15/60 minutes and creates
  explicit, short-lived consent for the **currently assigned** operator.
  New grant requires the current case revision. No operator-supplied tenant,
  customer identity, role or destination is accepted.
- SUPPORT checks consent and requests a diagnostic snapshot. Authentication,
  business identity, case assignment, current revision, owner grant,
  expiry and revocation are checked on every request.
- Diagnostic snapshot contains only 24-hour **counts** of canonical message,
  invoice, program and support facts. It returns no raw events, personal
  messages, customer identities, credentials, payment data or support secrets.
- The same canonical Event Spine records grants, withdrawals and each
  successful diagnostic disclosure, with source-derived idempotency and an
  optimistic transition guard shared by consent changes and views. An
  ambiguous retry replays the original receipt without duplicating a view.
- OWNER sees a scrubbed immutable audit trail and can revoke access at any
  time. Case release/resolve, claimant change and permission expiry
  immediately fail closed; a new claim requires a new consent.
- Existing support-case history and queue remain intact. The global security
  policy admits only exact UUID-scoped SUPPORT access/diagnostics paths;
  it still denies broad audit, data export and owner impersonation.

Evidence added:
`tests/unit/application/test_phase18_support_case_consent_access.py`,
`tests/integration/api/test_phase18_support_consent_diagnostics_http.py`,
`tests/unit/security/test_support_case_route_access_policy_phase18.py`
and an expanded source-locked Playwright support-console user journey.
For operator case transitions, the selected case, revision, action and original idempotency key remain frozen after an unknown acknowledgement, even when the case leaves the actionable queue. An exact replay is confirmed only for the matching business, case, expected revision, status and claimant. Queue read failure cannot create a fresh write; an operator must refresh or explicitly abandon the uncertain operation. The existing source-locked browser journey now includes a lost resolve response and exact retry. A separate signed SQLite/PostgreSQL loopback fixture exercises that path at mobile and desktop widths with actual canonical history and no provider calls.

The manifest is **mapped**, not parity-proven: complete donor semantics,
production PostgreSQL multi-worker contention, independently issued actual
support credentials, real customer consent in deployment and ClientPlatform
shutdown/migration all remain to be proven. These features must not be
advertised as available in production solely from fixtures and CI.

### Platform directory access review: donor main b2fdf2d05448c658888f19c9adf685ebdeca01ef

The donor's hidden `/platformdirectory` command searched by business ID, user ID,
or a literal name fragment, returned at most 20 rows, and recorded a
fingerprinted audit receipt. BusinessAIOS exposes the analogous operator
journey at `?directory_console=1` through the canonical control-plane
`POST /control-plane/admin/directory` route. The existing authenticated
platform-scope, security classification, RBAC, active tenant and quota
guards apply to every query; a regular OWNER or SUPPORT credential cannot
use it. An operator must have the configured platform tenant and existing
privileged control-plane permissions; the console never creates or grants
such a credential.

The directory service reads actual Organization facts (including archived
organizations of registered active tenants), canonical scope-aware grant
history, and the existing intake association. A registration association
is not reported as an active role. Counts describe explicit active role
assignments, not inferred staff membership. Queries and returned rows are
fingerprinted in the existing intake audit ledger before disclosure;
failed audit persistence denies the response. No query or key is written
to browser persistence or put in a URL. The console clears results on
revocation, query changes and logout.

Evidence is mapped, not parity-proven: the synthetic SQLite authenticated
HTTP journey and source-locked browser fixture cover role revocation,
operator scope, canonical naming and auditing. Disabled/deleting tenant
history and donor account consolidation are not part of this bounded active
tenant projection. Real platform credentials, PostgreSQL deployment and
donor migration/cutover still require independent acceptance. No customer,
membership or provider operation is changed by a lookup.
