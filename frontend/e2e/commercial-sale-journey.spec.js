import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import path from "node:path";
// Browser contract fixture only. The canonical payment/store HTTP implementation
// is independently covered by Python integration tests; this is NOT live PSP proof.
async function exerciseSale(page, info, finalApproval, phase) {
  const suffix = info.project.name.toLowerCase().replace(/[^a-z0-9]+/g, "-") + "-" + finalApproval + "-" + phase;
  let preparedOwner = null;
  if (phase === "experiment" && finalApproval === "rejected") {
    await page.goto("/");
    await page.getByLabel("Название бизнеса").fill("Commercial E2E " + suffix);
    await page.getByLabel("Email владельца").fill("sales-" + suffix + "@example.test");
    await page.getByLabel("Сфера").fill("education");
    await page.getByLabel("Город").fill("Amsterdam");
    await page.getByRole("button", { name: /Продолжить/ }).click();
    await page.getByRole("button", { name: /Больше клиентов/ }).click();
    await page.getByRole("button", { name: /Продолжить/ }).click();
    await page.locator("button.integration-card:not([disabled])").first().click();
    await page.getByRole("button", { name: /Продолжить/ }).click();
    await page.getByRole("button", { name: /Советник/ }).click();
  } else {
    // Ambiguous experiment recovery, CRM and checkout are returning-owner
    // operations. The independent rejected experiment retains full UI onboarding.
    // Provision through the real isolated CTA API and retain the actual
    // HttpOnly cookies in this fresh browser context. Never inject an API
    // key into the page or manually invent a workspace/session.
    const catalog = await page.request.get("/api/public-site/integrations");
    expect(catalog.status()).toBe(200);
    const provider = (await catalog.json()).items.find((item) => item.selectable);
    expect(provider?.provider_key).toBeTruthy();
    const registered = await page.request.post("/api/public-site/cta/start", {data: {
      business_name: "Commercial E2E " + suffix, email: "sales-" + suffix + "@example.test",
      industry: "education", city: "Amsterdam", website: "", business_model: "services",
      goal: "growth", autonomy_mode: "advisor", selected_providers: [provider.provider_key],
      intent: "growth", source: "businessaios_product_onboarding", requested_surface: "business_workspace"
    }});
    expect(registered.status()).toBe(200);
    preparedOwner = await registered.json();
    expect(preparedOwner.owner_session?.api_key).toBeTruthy();
    expect(preparedOwner.intake_id).toBeTruthy();
    const cookies = await page.context().cookies();
    for (const name of ["businessaios_owner_resume", "businessaios_owner_account"]) {
      const cookie = cookies.find((row) => row.name === name);
      expect(cookie?.httpOnly).toBe(true);
      expect(cookie.value).not.toBe(preparedOwner.owner_session.api_key);
    }
  }
  // One owner path also verifies a real earlier-panel expansion cannot steal
  // the source selector's click before the scoped read is sent.
  let releaseDiscovery = () => {};
  let discoveryReady;
  if (finalApproval === "rejected" && phase === "experiment") {
    const held = new Promise((resolve) => { releaseDiscovery = resolve; });
    let fetched;
    discoveryReady = new Promise((resolve) => { fetched = resolve; });
    await page.route("**/api/business-workspace/discovery", async (route) => {
      const response = await route.fetch();
      fetched(response.status());
      await held;
      await route.fulfill({ response });
    });
  }
  const registration = page.waitForResponse((response) => preparedOwner
    ? new URL(response.url()).pathname === `/api/public-site/cta/${preparedOwner.intake_id}` && response.request().method() === "GET"
    : response.url().includes("/api/public-site/cta/start") && response.request().method() === "POST");
  const ownerReady = registration.then(async (result) => {
    expect(result.status()).toBe(200);
    const owner = await result.json();
    expect(owner.owner_session?.api_key).toBeTruthy();
    if (preparedOwner) {
      expect(owner.tenant_id).toBe(preparedOwner.tenant_id);
      expect(owner.business_id).toBe(preparedOwner.business_id);
      expect(owner.user_id).toBe(preparedOwner.user_id);
      expect(owner.intake_id).toBe(preparedOwner.intake_id);
      expect(owner.owner_session.api_key).not.toBe(preparedOwner.owner_session.api_key);
    }
    return owner;
  });

  const lead = {
    lead_id: "lead-fixture", customer_id: "customer-fixture", conversation_id: "conversation-fixture",
    channel: "telegram", sales_stage: "new", lifecycle_status: "active"
  };
  const program = {
    id: "paid-fixture", title: "Опубликованная программа", status: "active", access_mode: "paid",
    lessons: [
      { position: 1, title: "Урок", content_kind: "text", content_ref: "Материал" }
    ]
  };
  const offer = {
    offer_id: "basic", catalog_id: "catalog-fixture", program_id: program.id,
    amount_minor: 89000, currency: "RUB", fingerprint: "b".repeat(64)
  };
  const created = [];
  let completionMode="exact";
  const reviewFingerprint="a".repeat(64), reviewCandidates=["old-completed","other-owner",lead.lead_id,...Array.from({length:7},(_,i)=>"candidate-"+i)];
  function completionFixture(owner){
    const scope={tenant_id:owner.tenant_id,business_id:owner.business_id};
    const keys=["impression_to_click","click_to_bot_start","bot_start_to_lead","lead_to_qualification","qualification_to_order","order_to_payment","payment_to_repeat"];
    const stageRows=keys.map((stage_id,i)=>({stage_id,review_only:true,
      previous_stage_count:i===3?30:i===4||i===5?20:null,
      current_stage_count:i>=3&&i<=5?20:null,unknown_count:i>=3&&i<=5?0:null,
      observed_loss_rate:i===3?0.3333:i===4||i===5?0:null,
      evidence_ref_count:i>=3&&i<=5?1:0,evidence_refs:i>=3&&i<=5?["lead_fact:fixture"]:[],
      review_lead_ids:i===3?reviewCandidates:[],potential_causes:i===3?["qualification_not_recorded"]:i>=3&&i<=5?[]:["exact_stage_binding_unavailable"]}));
    const day=86400000;
    return {
      mature_funnel_loss:{scope:{...scope,scope_type:"BUSINESS",direction_id:null,offering_id:null,offering_ids:[]},basis:"canonical_mature_lead_30d",horizon_days:30,observed_at_ms:1000,cohort_start_ms:1000-90*day,cohort_end_ms:1000-30*day,causality_proven:false,outreach_authorized:false,diagnostic_counts:{},stages:stageRows,primary_review_stage:"lead_to_qualification",qualification_fingerprint:reviewFingerprint},
      mature_qualification_advisory:{actor_id:"fixture-owner",action_id:"mature-qualification-"+reviewFingerprint,goal:{mature_qualification_fingerprint:reviewFingerprint,constraints:["mature-qualification:"+reviewFingerprint]},saved_hypothesis_ids:["saved-hypothesis"],hypothesis:{title:"Разбор квалификации",mechanism:"Уточнить потребность",expected_impact:"Проверить факты",metric:"canonical_mature_lead_qualification_30d",horizon_days:30,action_hints:{mature_qualification_fingerprint:reviewFingerprint,review_key:"mature-qualification:"+reviewFingerprint,scope:"BUSINESS",advisory_only:true,external_writes:false,causality_proven:false,budget_minor:0,minimum_sample:30,lead_count:30,qualified_count:20,evidence_ref_count:1,evidence_refs:["lead_fact:fixture"],review_lead_ids:reviewCandidates}}},
      mature_growth_work:{...scope,causality_proven:false,outreach_sent:false,limited:true,rows:Array.from({length:50},(_,i)=>({growth_review:"b".repeat(64),hypothesis_id:"old-hypothesis",generation_event_id:"generation-"+i,lead_id:"former-"+i,work_fact_id:"work-"+i,plan_created_ms:1,work_at_ms:100+i,window_end_ms:100+i+30*day,qualification_fact_id:null,qualification_at_ms:null,captured_orders:0,currently_eligible_orders:0})),
        review_completion:completionMode==="missing"?null:{growth_review:completionMode==="foreign"?"c".repeat(64):reviewFingerprint,completed_lead_ids:["old-completed"],blocked_lead_ids:["other-owner"]}}
    };
  }
  if (phase === "reconciliation") {
    const base = {customer_id:lead.customer_id,lead_id:lead.lead_id,program_id:program.id,offer_id:offer.offer_id,
      currency:"RUB",amount_minor:89000,paid_minor:0,invoice_status:"issued",status:"active",provider_verified:false};
    created.push({...base,order_id:"order-fixture",invoice_id:"invoice-fixture"},
      {...base,order_id:"offering-order-fixture",invoice_id:"offering-invoice-fixture",program_id:null,offering_id:"fixture-offering",
       offering_title:"Универсальное предложение",amount_minor:150000,offer_id:"fixture-offering"},
      {...base,order_id:"xtr-order-fixture",invoice_id:"xtr-invoice-fixture",currency:"XTR",
       amount_minor:100,paid_minor:100,invoice_status:"paid"});
  }
  const seenKeys = [];
  let failedOrderAttempt = true;
  let unsafeCheckout = true;
  let checkoutAttempts = 0;
  let providerSettled = false;
  let providerRefunded = false;
  let providerCredited = false;
  let providerRefundVerified = false;
  let reconcileAttempts = 0;
  let reconciliationScope = "foreign", holdReconciliation = null;
  let capturedAuthorization = 0;
  const followupKeys = [];
  let approvalStatus = "requested";
  let lookupForeign = false;
  let metricsForeign = true, reviewMalformed = true, lossMalformed = false;
  let qualificationMalformed = true, proposalMalformed = true, proposalFingerprint = "a".repeat(64);
  let forgedDraftReadback = finalApproval === "delivered";
  const draftRows = [], draftKeys = [], discardKeys = [];
  let advisoryStale = true;
  const json = (route, body, status = 200) => route.fulfill({
    status, contentType: "application/json", body: JSON.stringify(body)
  });

  // This scenario substitutes only the synthetic sales-source transport.
  // Its scoped catalog must advertise that same fixture capability; keep
  // the real signed catalog response and every other capability unchanged.
  if (phase === "experiment") await page.route("**/api/business-workspace/providers", async (route) => {
    const owner = await ownerReady;
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    const catalog = await response.json();
    expect(catalog).toMatchObject({tenant_id:owner.tenant_id,business_id:owner.business_id,
      scope_source:"authenticated_owner_session"});
    expect(typeof catalog.optional_reads?.sales_sources).toBe("boolean");
    expect(typeof catalog.optional_reads?.communications).toBe("boolean");
    return route.fulfill({response,json:{...catalog,optional_reads:{...catalog.optional_reads,sales_sources:true}}});
  });
  await page.route("**/api/business-workspace/sales-sources*", async (route) => {
    const owner = await ownerReady;
    const source = new URL(route.request().url()).searchParams.get("source") || "channels";
    const view = (key, title, loss_stages) => ({
      key, title, kind: "channels", providers: [key], connected: true, read_confirmed: true,
      contacts: 10, deals: 10, funnel: { won: 0, lost: 3, open: 7, stale: 2, win_rate: 0,
        stale_after_days: 14, basis: "observed_stages", stage_conversion: [{from:"checkout",to:"won",reached:0,base:0,rate:null}], loss_stages }
    });
    expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
    return json(route, { tenant_id: owner.tenant_id, business_id: owner.business_id,
      canonical_source: "channels", selected_source: source, available: ["channels", "second"],
      sources: [view("channels", "Мессенджеры", { engaged: 3, qualified: 0 }),
        view("second", "Другой источник", { engaged: 1, qualified: 2 })] });
  });
  await page.route("**/api/business-workspace/programs", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const owner = await ownerReady;
    return json(route, { programs: [{ ...program, tenant_id: owner.tenant_id, business_id: owner.business_id }] });
  });
  await page.route("**/api/actions/execute", async (route) => {
    const req = route.request();
    const owner = await ownerReady;
    const body = req.postDataJSON();
    if (body.action_type === "create_experiment@v1") {
      const expected = "exp_" + proposalFingerprint.slice(0, 32);
      expect(body.payload).toMatchObject({ tenant_id: owner.tenant_id, business_id: owner.business_id,
        experiment_id: expected, draft_only: true, subject_key: "lead", audience_key: "telegram",
        primary_metric: "canonical_lead_verified_capture_30d", overlap_keys: ["lead_qualification:telegram"] });
      const key = "qualification-draft-" + proposalFingerprint + (draftRows.length ? "-after-discard-1" : "");
      expect(req.headers()["x-action-id"]).toBe(key);
      expect(req.headers()["x-idempotency-key"]).toBe(key);
      draftKeys.push(key);
      expect(draftRows.filter(row => row.status === "draft")).toHaveLength(0);
      const planFingerprint = draftRows.length ? "e".repeat(64) : "b".repeat(64);
      draftRows.push({experiment_id: expected, status: "draft", name: body.payload.name, hypothesis: body.payload.hypothesis,
        owned_by_session: true, discard_receipt: null,
        subject_key: body.payload.subject_key, audience_key: "telegram", assignment_count: 0, result_count: 0,
        current_cohort: true, historical_cohort_fingerprint: proposalFingerprint, plan_fingerprint: planFingerprint,
        variants: body.payload.variants.map((v, i) => ({...v, variant_id: "var_" + i})),
        metrics: [{metric_key: body.payload.primary_metric, direction: "increase", minimum_detectable_effect: 0, guardrail: false}],
        minimum_sample_size: body.payload.minimum_sample_size, duration_days: body.payload.duration_days,
        sample_basis: body.payload.metadata.sample_basis, overlap_keys: body.payload.overlap_keys});
      // Ambiguous response after a durable state change must be reconciled, not re-executed.
      if (finalApproval === "delivered") return json(route, {detail: "response_lost"}, 503);
      return json(route, {status:"verified", details:{experiment_id:expected, experiment_status:"draft", plan_fingerprint:planFingerprint}});
    }
    if (body.action_type === "discard_experiment_draft@v1") {
      const row = draftRows[0], key = "qualification-discard-" + row.plan_fingerprint;
      expect(body.payload).toEqual({tenant_id: owner.tenant_id, business_id: owner.business_id, experiment_id:row.experiment_id,
        expected_plan_fingerprint:row.plan_fingerprint, confirmed_discard:true});
      expect(req.headers()["x-action-id"]).toBe(key);
      expect(req.headers()["x-idempotency-key"]).toBe(key);
      discardKeys.push(key); expect(discardKeys).toHaveLength(1);
      const receipt={expected_plan_fingerprint:row.plan_fingerprint, decision_id:"discard-decision",correlation_id:"discard-correlation"};
      row.status="discarded"; row.discard_receipt=receipt; row.plan_fingerprint="d".repeat(64);
      if (finalApproval === "delivered") return json(route, {detail:"response_lost"},503);
      return json(route,{status:"verified",details:{experiment_id:row.experiment_id,experiment_status:"discarded",
        plan_fingerprint:row.plan_fingerprint,decision_id:receipt.decision_id,correlation_id:receipt.correlation_id}});
    }
    expect(body.action_type).toBe("sales_pipeline@v1");
    expect(body.payload.business_id).toBe(owner.business_id);
    expect(body.payload.op).toBe("crm_followup");
    expect(JSON.parse(body.payload.arg)).toEqual({ lead_id: lead.lead_id, text: followupKeys.length < 2 ? "Уточнить удобное время" : "Новая явная заявка" });
    followupKeys.push(req.headers()["x-idempotency-key"]);
    if (followupKeys.length === 1) return json(route, { detail: "response_lost" }, 503);
    if (followupKeys.length > 2) approvalStatus = "requested";
    return json(route, { status: "accepted", details: {
      decision_id: "api-command:" + owner.tenant_id + ":" + followupKeys.at(-1)
    } });
  });
  await page.route("**/api/control-plane/approvals/open?*", async (route) => {
    const owner = await ownerReady;
    const row = {
      approval_id: followupKeys.length > 2 ? "approval-new-fixture" : "approval-fixture", status: approvalStatus,
      metadata: {
        decision_id: "api-command:" + owner.tenant_id + ":" + followupKeys.at(-1),
        action_name: "provider.telegram_bot.message_send",
        approval_resume_context: { business_id: owner.business_id },
        approval_completion_context: { sales_followup: { crm_lead_id: lead.lead_id } }
      }
    };
    const exact = new URL(route.request().url()).searchParams.get("approval_id");
    const records = followupKeys.length < 2 || approvalStatus !== "requested" ? [] : [row];
    const lookup = exact === row.approval_id ? (lookupForeign ? {
      ...row, metadata: { ...row.metadata, approval_completion_context: { sales_followup: { crm_lead_id: "other-lead" } } }
    } : row) : null;
    const resume_candidates = approvalStatus === "approved" ? [{
      approval_id: row.approval_id, action_name: row.metadata.action_name,
      business_id: owner.business_id, resume_ready: true, completion_disposition: "delivered"
    }] : [];
    return json(route, { records, lookup, resume_candidates });
  });
  await page.route("**/api/business-workspace/commercial/**", async (route) => {
    const owner = await ownerReady;
    const req = route.request();
    if (req.headers()["x-api-key"] === owner.owner_session.api_key) capturedAuthorization++;
    const path = new URL(req.url()).pathname;
    if (path.endsWith("/services") && req.method() === "GET")
      return json(route, {tenant_id: owner.tenant_id, business_id: owner.business_id, booking_time_zone: "Europe/Moscow", offer_page:0, slot_page:0, view_revision:"b".repeat(64), offers_total: 2, slots_total: 0, booked_total: 0, slots: [],
        offerings: [{id: "fixture-offering", title: "Универсальное предложение", format: "individual", quote: {offering_id: "fixture-offering", offer_id: "fixture-offering", catalog_id: "business_admin@v1", title: "Универсальное предложение", amount_minor: 150000, currency: "RUB", fingerprint: "a".repeat(64)}},
          {id:"blocked-offering",title:"Архивное направление",format:"individual",quote:null,quote_unavailable_reason:"commercial_scope_offering_unavailable"}]});
    if (path.endsWith("/qualification-experiments") && req.method() === "GET")
      return json(route, {tenant_id: owner.tenant_id, business_id: owner.business_id, experiments: forgedDraftReadback ?
        draftRows.map(row => ({...row, hypothesis: "Другая гипотеза при том же ID"})) : draftRows});
    if (path.endsWith("/funnel-metrics") && req.method() === "GET")
      return json(route, { tenant_id: owner.tenant_id, business_id: metricsForeign ? "foreign" : owner.business_id,
        ...(phase==="growth-completion"?completionFixture(owner):{}),
        lead_count: 1, order_count: created.length, externally_verified_order_count: providerSettled && created[0]?.strict_capture_verified !== false ? 1 : 0,
        legacy_payment_provenance_unknown_order_count: providerSettled && created[0]?.strict_capture_verified === false ? 1 : 0,
        legacy_payment_provenance_unknown_minor_by_currency: providerSettled && created[0]?.strict_capture_verified === false ? {RUB: offer.amount_minor} : {},
        current_legacy_eligible_minor_by_currency: {},
        first_party_attribution: {owner_recorded_only: true, money: [], funnels: []},
        currently_eligible_order_count: providerSettled && !providerRefunded ? 1 : 0,
        verified_gross_captured_minor_by_currency: providerSettled && created[0]?.strict_capture_verified !== false ? {RUB: offer.amount_minor} : {},
        current_eligible_minor_by_currency: providerSettled && !providerRefunded ? {RUB: offer.amount_minor} : {},
        observed_at_ms: 1000, stages: {new: 1}, loss_stage_review: lossMalformed ? {qualified: [{lead_id:lead.lead_id,channel:"telegram",archived:false,fact_id:"same",prior_stage_fact_id:"same",lost_at_ms:500}]} : {}, overdue_lead_review_limited: false,
        overdue_lead_review: [{lead_id: lead.lead_id, stage:"new", channel:"telegram", due_at_ms:500,
          origin_status:"verified_first_party", product_refs_from_orders:[], review_only:true, outreach_authorized:false}],
        overdue_followup_by_stage: {new: 1}, priority_review_stages: ["new"], net_revenue_not_computed: true,
        order_review_by_blocker: reviewMalformed ? {payment_pending: {order_ids: ["impossible-order"], verified_minor_by_currency: {}}}
          : created.length && (!providerSettled || providerRefunded) ? {
              [providerRefunded ? "payment_reversed_or_disputed" : "payment_pending"]: {
                order_ids: [created[0].order_id], verified_minor_by_currency: providerRefunded && created[0]?.strict_capture_verified !== false ? {RUB: offer.amount_minor} : {}
              }
            } : {},
        buyer_qualification: { basis: "canonical_lead_verified_capture_30d", horizon_days: 30, proof_available: true, channels: [
          { channel: "telegram", older_leads: 20, older_captures: 2, recent_leads: 10, recent_captures: 1,
            unverified_money_leads: 0, historical_capture_rate: qualificationMalformed ? 0.9 : 0.1 },
          { channel: "vk", older_leads: 2, older_captures: 1, recent_leads: 0, recent_captures: 0,
            unverified_money_leads: 0, historical_capture_rate: null }
        ], experiment_proposals: [{channel: "telegram", status: "blocked_before_execution", action_type: "create_experiment@v1",
          blocking_reasons: ["measurement_assignment_unverified", "owner_decision_authority_required"],
          payload: {tenant_id: owner.tenant_id, business_id: owner.business_id, experiment_id: "exp_" + proposalFingerprint.slice(0, 32),
            subject_key: proposalMalformed ? "customer" : "lead", overlap_keys: ["lead_qualification:telegram"], audience_key: "telegram", primary_metric: "canonical_lead_verified_capture_30d", minimum_sample_size: 100, duration_days: 60,
            name: "Проверка квалификации обращений", hypothesis: "Уточнение потребности может изменить частоту оплат.",
            metadata: {historical_cohort_fingerprint: proposalFingerprint, sample_basis: "operational_floor_not_power_calculation"},
            variants: [{name: "Текущий сценарий", role: "control", traffic_share: 0.5},
              {name: "Уточнение потребности", role: "treatment", traffic_share: 0.5}]}}] } });
    if (path.endsWith("/orders/order-fixture/attribution") && req.method() === "GET")
      return json(route, {kind: "attribution_result", payload: {tenant_id: owner.tenant_id, business_id: owner.business_id,
        chain: {conversion: "order-fixture", interaction: "message:verified-origin", payment: providerSettled ? "verified-payment" : ""}, verified: providerSettled && !providerRefunded,
        current_payment_eligible: providerSettled && !providerRefunded, causality_level: "correlated",
        missing_chain: ["goal", "action", "outcome"], learning_blockers: ["goal", "action", "outcome"], learning_eligible: false,
        first_party_origin: {status: "verified_first_party", lead_id: lead.lead_id, channel: "telegram", interaction_id: "message:verified-origin", observed_at_ms: 100},
        financial_evidence: {currency: "RUB", verified_capture_minor: providerSettled ? 89000 : null,
          current_eligible_minor: providerSettled && !providerRefunded ? 89000 : null,
          readiness_reason: providerRefunded ? "payment_reversed_or_disputed" : "ready_for_governed_execution",
          verified_acquisition_cost_minor: null, profit_minor: null},
        conversion_export: {status: "blocked", sent: false, missing: ["verified_provider_click_identity", "conversion_export_consent", "configured_conversion_export_destination"]} }});
    if (path.endsWith("/leads") && req.method() === "GET")
      return json(route, { leads: [lead], work: { endpoint: "/actions/execute", action_type: "sales_pipeline@v1",
        tenant_id: owner.tenant_id, business_id: owner.business_id, actor_id: "owner-fixture",
        ops: ["crm_followup"], stages: [] } });
    if (path.endsWith("/leads/" + lead.lead_id + "/context"))
      return json(route, { tenant_id: owner.tenant_id, business_id: owner.business_id, lead_id: lead.lead_id,
        context_fingerprint: "fixture", orders: [], inbound_message_count: 1, sales_stage: "new" });
    if (path.endsWith("/leads/" + lead.lead_id + "/funnel-advisory"))
      return json(route, { tenant_id: owner.tenant_id, business_id: owner.business_id, lead_id: lead.lead_id,
        context_fingerprint: advisoryStale ? "another-revision" : "fixture", advisory_only: true, derived_stage: "engaged" });
    if (path.endsWith("/offers/" + program.id) && req.method() === "GET")
      return json(route, { program_id: program.id, offers: [offer] });
    if (path.endsWith("/orders") && req.method() === "GET")
      return json(route, { orders: created });
    if (path.endsWith("/reconciliation") && req.method() === "GET") {
      if (holdReconciliation) await holdReconciliation;
      expect(req.headers()["x-api-key"]).toBe(owner.owner_session.api_key);
      const drift=(drift_key,expected_minor,observed_minor,currency,invoice_id=null,currencies=[])=>({drift_key,expected_minor,observed_minor,delta_minor:observed_minor-expected_minor,currency,invoice_id,currencies,severity:"high"});
      return json(route, {tenant_id:owner.tenant_id,business_id:reconciliationScope==="foreign"?"foreign":owner.business_id,
        ledger_source:"billing.invoice_registry",clean:false,invoices_checked:3,psp_verified:2,incomplete_order_ids:[],drifts:[
          drift("commercial_psp_proof_without_full_payment",150000,0,"RUB","offering-invoice-fixture"),
          drift("commercial_paid_without_psp_proof",0,100,"XTR","xtr-invoice-fixture"),
          drift("commercial_paid_vs_psp_verified",150000,0,"RUB"),
          drift("commercial_paid_vs_psp_verified",0,100,"XTR"),
          drift("commercial_mixed_currency",0,0,null,null,["RUB","XTR"])
        ]});
    }
    if (path.endsWith("/orders") && req.method() === "POST") {
      const body = req.postDataJSON();
      seenKeys.push(body.idempotency_key);
      if (body.offering_id) {
        expect(Object.keys(body).sort()).toEqual(["customer_id", "idempotency_key", "lead_id", "offering_id", "offer_fingerprint"].sort());
        expect(body).toMatchObject({customer_id: lead.customer_id, lead_id: lead.lead_id, offering_id: "fixture-offering", offer_fingerprint: "a".repeat(64)});
        const saved = {order_id: "offering-order-fixture", invoice_id: "offering-invoice-fixture", customer_id: lead.customer_id,
          lead_id: lead.lead_id, program_id: null, offering_id: body.offering_id, offering_title: "Универсальное предложение", offer_id: body.offering_id, offer_fingerprint: body.offer_fingerprint,
          currency: "RUB", amount_minor: 150000, paid_minor: 0, invoice_status: "issued", status: "active", provider_verified: false,
          strict_capture_verified: false, current_payment_eligible: false, checkout_supported: false, fulfilment_supported: false,
          payment_readiness_reason: "offering_payment_and_fulfilment_authority_unconfigured"};
        if (created.length === 1) created.push(saved);
        return json(route, created[1]);
      }
      expect(Object.keys(body).sort()).toEqual(
        ["customer_id", "idempotency_key", "lead_id", "offer_id", "program_id", "currency", "offer_fingerprint"].sort());
      expect(body.lead_id).toBe(lead.lead_id);
      expect(body.customer_id).toBe(lead.customer_id);
      expect(body.program_id).toBe(program.id);
      expect(body.offer_id).toBe(offer.offer_id);
      expect(body.currency).toBe(offer.currency);
      expect(body.offer_fingerprint).toBe(offer.fingerprint);
      const order = {
        order_id: "order-fixture", invoice_id: "invoice-fixture",
        customer_id: lead.customer_id, lead_id: lead.lead_id,
        program_id: program.id, offer_id: offer.offer_id, offer_fingerprint: offer.fingerprint,
        currency: offer.currency, amount_minor: offer.amount_minor,
        paid_minor: 0, invoice_status: "issued",
        status: "active", provider_verified: false
      };
      if (!created.length) created.push(order);
      if (failedOrderAttempt) {
        // Persistence succeeded, but the transport returned an ambiguous error.
        // Retrying with a new operation ID would create a duplicate invoice.
        failedOrderAttempt = false;
        return json(route, { detail: "response_lost_after_commit" }, 503);
      }
      return json(route, created[0]);
    }
    if (path.endsWith("/orders/offering-order-fixture") && req.method() === "GET")
      return json(route, created[1]);
    if (path.endsWith("/orders/order-fixture") && req.method() === "GET")
      return json(route, created[0]);
    if (path.endsWith("/orders/order-fixture/checkout") && req.method() === "POST") {
      checkoutAttempts++;
      return json(route, {
        ...created[0], tenant_id: owner.tenant_id, business_id: owner.business_id,
        status: "awaiting_payment", external_reference: "psp-fixture",
        checkout_url: unsafeCheckout ? "http://unsafe.example/pay" : "https://payments.example.test/pay"
      });
    }
    if (path.endsWith("/orders/order-fixture/reconcile") && req.method() === "POST") {
      reconcileAttempts++;
      expect(req.postDataJSON()).toEqual({});
      if (providerSettled) {
        Object.assign(created[0], {
          invoice_status: providerCredited ? "credited" : "paid", paid_minor: offer.amount_minor, provider_verified: true,
          strict_capture_verified: providerRefundVerified || created[0].strict_capture_verified,
          current_payment_eligible: !providerRefunded && !providerCredited,
          payment_readiness_reason: providerCredited ? "invoice_not_paid" : providerRefunded ? "payment_reversed_or_disputed" : "ready_for_governed_execution"
        });
      }
      return json(route, {
        order_id: created[0].order_id, invoice_id: created[0].invoice_id,
        paid_minor: created[0].paid_minor, total_minor: offer.amount_minor,
        billing_status: created[0].invoice_status,
        provider_verified: created[0].provider_verified,
        provider_status: providerRefunded ? "refunded" : providerSettled ? "succeeded" : "pending",
        ...(providerRefundVerified ? {
          refund_observation_status: "complete_payment_lifetime", refund_observed_at: "2026-12-25T10:00:00Z",
          verified_refunded_minor: 10000, verified_net_minor: offer.amount_minor - 10000,
          refund_evidence_ids: ["canonical-refund-record"]
        } : {})
      });
    }
    return json(route, { detail: "fixture_unhandled_route" }, 404);
  });
  if (preparedOwner) await page.goto(`/?intake_id=${encodeURIComponent(preparedOwner.intake_id)}`);
  else await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const actualOwner = await ownerReady;
  // Playwright APIRequestContext bypasses the page's provider fixture routes.
  const provisional = await page.request.get("/api/business-workspace/commercial/funnel-metrics", {
    headers: {"X-API-Key": actualOwner.owner_session.api_key}
  });
  expect(provisional.status()).toBe(403);
  expect((await provisional.json()).detail).toBe("commercial_scope_access_denied");
  // Model a separately verified owner in the disposable test store, not an automatic CTA grant.
  execFileSync(process.env.BAIOS_E2E_PYTHON || "python", ["-m", "tests.browser.seed_verified_cta_owner",
    String(info.config.metadata.isolatedRuntimeRoot), actualOwner.intake_id, actualOwner.tenant_id,
    actualOwner.business_id, actualOwner.user_id], { cwd: path.resolve(".."), stdio: "pipe" });
  const actual = await page.request.get("/api/business-workspace/commercial/funnel-metrics", {
    headers: {"X-API-Key": actualOwner.owner_session.api_key}
  });
  expect(actual.status()).toBe(200);
  const actualBody = await actual.json();
  expect(actualBody.tenant_id).toBe(actualOwner.tenant_id);
  expect(actualBody.business_id).toBe(actualOwner.business_id);
  expect(actualBody.buyer_qualification).toMatchObject({basis: "canonical_lead_verified_capture_30d", horizon_days: 30, channels: []});
  expect(actualBody.order_review_by_blocker).toEqual({});
  expect(actualBody.overdue_lead_review).toEqual([]);
  const salesLink = page.getByRole("link", { name: "Продажи", exact: true });
  if (await salesLink.isVisible()) await salesLink.click();
  if (phase === "experiment") {
    const funnel = page.getByLabel("Воронка продаж");
    await expect(funnel.getByText(/Приоритет проверки:.*3 закрытых отказов/)).toBeVisible();
    await expect(funnel.getByText(/не доказанная причина потери/)).toBeVisible();
    await expect(funnel.getByText(/Выигранная сделка не подтверждает оплату/)).toBeVisible();
    await expect(funnel.getByText("нет данных", {exact:true})).toBeVisible();
    const sourceButton = page.getByRole("button", { name: "Показать этот источник" });
    if (discoveryReady) {
      try {
        expect(await discoveryReady).toBe(200);
        await expect(page.getByText("Восстанавливаем кабинет и проверяем подключения…")).toHaveCount(0);
        await expect(page.locator('section[aria-labelledby="owner-start-title"]').getByText("Только подтверждённые факты")).toBeVisible();
        await page.evaluate(() => { document.documentElement.style.overflowAnchor = "none"; });
        await sourceButton.scrollIntoViewIfNeeded();
        const before = await sourceButton.boundingBox();
        expect(before).toBeTruthy();
        const x = before.x + before.width / 2, y = before.y + before.height / 2;
        await page.evaluate(() => { window.__sourceDown = ""; document.addEventListener("pointerdown", (event) => { window.__sourceDown = event.target.closest("button")?.textContent?.trim() || ""; }, { once: true, capture: true }); });
        await page.mouse.move(x, y);
        await page.mouse.down();
        expect(await page.evaluate(() => window.__sourceDown)).toBe("Показать этот источник");
        releaseDiscovery();
        await expect(page.locator("[data-discovery-field-key]").first()).toBeVisible();
        const after = await sourceButton.boundingBox();
        expect(Math.abs(after.y - before.y)).toBeGreaterThan(1);
        const sourceRead = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith("/business-workspace/sales-sources") && new URL(response.url()).searchParams.get("source") === "second" && response.request().method() === "GET");
        await page.mouse.up();
        expect((await sourceRead).status()).toBe(200);
      } finally { releaseDiscovery(); }
    } else {
      await sourceButton.click();
    }
    await expect(funnel.getByText("Убедительного ключевого этапа пока нет.")).toBeVisible();
    await expect(funnel.getByText(/Приоритет проверки/)).toHaveCount(0);
  }
  const financeNav = page.getByRole("link", {name: "Финансы", exact: true});
  const openFinance = page.getByText("Открыть заказы и платежи", {exact: true});
  await expect(financeNav.or(openFinance)).toBeVisible();
  if (await financeNav.isVisible()) await financeNav.click();
  else await openFinance.click();
  const panel = page.getByRole("region", { name: "Заказы и платежи" });
  await expect(panel.getByLabel("Обращение клиента").locator("option", { hasText: lead.customer_id })).toHaveCount(1);
  await panel.getByRole("button", { name: "Обновить" }).click();
  const metrics = panel.getByLabel("Подтверждённые коммерческие показатели");
  if (phase === "growth-completion") {
    metricsForeign=reviewMalformed=qualificationMalformed=proposalMalformed=lossMalformed=false;
    const read=metrics.getByRole("button",{name:"Проверить показатели"});
    await read.click();
    const hypothesis=metrics.getByLabel("Гипотеза квалификации по зрелым обращениям");
    await expect(hypothesis.getByText("По этой гипотезе уже подтверждено действий: 1.")).toBeVisible();
    await expect(hypothesis.getByText(/Ранее записано без текущего подтверждения: 1/)).toBeVisible();
    await expect(hypothesis.getByRole("button",{name:"Разобрать по гипотезе № "+lead.lead_id.slice(-8)})).toBeEnabled();
    await expect(hypothesis.getByRole("button",{name:"Разобрать по гипотезе № "+"old-completed".slice(-8)})).toHaveCount(0);
    await expect(hypothesis.getByRole("button",{name:"Разобрать по гипотезе № "+"other-owner".slice(-8)})).toHaveCount(0);
    completionMode="missing";
    await read.click();
    await expect(hypothesis.getByText(/Полное подтверждение ранее записанных действий недоступно/)).toBeVisible();
    await expect(hypothesis.getByRole("button",{name:/Разобрать по гипотезе/})).toHaveCount(0);
    completionMode="foreign";
    await read.click();
    await expect(metrics.getByText(/Данные не подтверждены/)).toBeVisible();
    await expect(hypothesis.getByRole("button",{name:/Разобрать по гипотезе/})).toHaveCount(0);
    return;
  }
  if (phase === "reconciliation") {
    // The isolated preview enables the default-off read-only diagnostic. A
    // historical native-channel XTR order and a RUB order must never be added
    // together or converted into a claimed profit/loss. Provider evidence here
    // is a controlled browser contract fixture, not a financial operation.
    await expect(panel.getByText("Заказов: 3.",{exact:false})).toBeVisible();
    const reconciliation=panel.locator(".commercial-reconciliation");
    const checkAccounts=reconciliation.getByRole("button",{name:"Сверить счета с платёжной системой"});
    await checkAccounts.click();
    await expect(reconciliation.getByRole("alert")).toContainText("Ответ не совпадает с текущими счетами");
    expect(await reconciliation.getByText(/мин. ед./).count()).toBe(0);
    reconciliationScope="current";
    await checkAccounts.click();
    await expect(reconciliation.getByText(/Итог:.*150000 мин. ед. RUB/)).toBeVisible();
    await expect(reconciliation.getByText(/Итог:.*100 мин. ед. XTR/)).toBeVisible();
    await expect(reconciliation.getByText(/Разные валюты в сверке/)).toContainText("сумма не установлена");
    await expect(reconciliation.getByText(/Разные валюты в сверке/)).not.toContainText("мин. ед.");
    await expect(reconciliation.getByRole("status")).toContainText("не убыток или прибыль");
    await reconciliation.getByRole("button",{name:"Открыть заказ xtr-order-fixture"}).click();
    await expect(panel.getByText("Заказ: xtr-order-fixture",{exact:true})).toBeVisible();
    // A refresh invalidates the ongoing result even if the old response arrives
    // after the new current order list. No stale accounting amount is shown.
    let releaseReconciliation;holdReconciliation=new Promise(resolve=>{releaseReconciliation=resolve;});
    const sent=page.waitForRequest(r=>new URL(r.url()).pathname.endsWith("/commercial/reconciliation")&&r.method()==="GET");
    const reply=page.waitForResponse(r=>new URL(r.url()).pathname.endsWith("/commercial/reconciliation"));
    await checkAccounts.click();await sent;
    try {await panel.getByRole("button",{name:"Обновить"}).click();await expect(panel.getByText("Заказов: 3.",{exact:false})).toBeVisible();}
    finally {releaseReconciliation();}
    await (await reply).finished();
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    await expect(reconciliation.getByRole("status")).toHaveCount(0);
    expect(seenKeys).toEqual([]);
    expect(followupKeys).toEqual([]);
    expect(draftKeys).toEqual([]);
    expect(checkoutAttempts).toBe(0);
    expect(reconcileAttempts).toBe(0);
    expect(await page.evaluate(() => [...Object.entries(localStorage), ...Object.entries(sessionStorage)]
      .some(([key,value]) => (key + value).includes("ak_")))).toBe(false);
    return;
  }
  if (phase === "experiment") {
    if (finalApproval === "rejected") {
      // The independent full onboarding case retains every malformed and
      // foreign evidence fixture, exactly as before. Ambiguous save/cancel
      // starts from a valid current-owner snapshot so it exercises its
      // distinct lost-ack and forged-readback paths within the same deadline.
      await metrics.getByRole("button", {name: "Проверить показатели"}).click();
      await expect(metrics.getByRole("alert")).toContainText("Данные не подтверждены");
      metricsForeign = false;
      await metrics.getByRole("button", {name: "Проверить показатели"}).click();
      await expect(metrics.getByRole("alert")).toContainText("Данные не подтверждены");
      reviewMalformed = false;
      await metrics.getByRole("button", {name: "Проверить показатели"}).click();
      await expect(metrics.getByRole("alert")).toContainText("Данные не подтверждены");
      qualificationMalformed = false;
      await metrics.getByRole("button", {name: "Проверить показатели"}).click();
      await expect(metrics.getByRole("alert")).toContainText("Данные не подтверждены");
      proposalMalformed = false;
      await metrics.getByRole("button", {name: "Проверить показатели"}).click();
      await expect(metrics.getByText("Нет обращений, отмеченных потерянными.")).toBeVisible();
      lossMalformed = true;
      await metrics.getByRole("button", {name: "Проверить показатели"}).click();
      await expect(metrics.getByRole("alert")).toContainText("Данные не подтверждены");
      lossMalformed = false;
    } else {
      metricsForeign = reviewMalformed = qualificationMalformed = proposalMalformed = lossMalformed = false;
    }
    await metrics.getByRole("button", {name: "Проверить показатели"}).click();
    await expect(metrics.getByText("Приоритет проверки просроченных контактов: новый — 1.")).toBeVisible();
    const qualification = metrics.getByLabel("Историческая проверка квалификации");
    await expect(qualification.getByText("Контрольный исторический ориентир: 10%.")).toBeVisible();
    await expect(qualification.getByText(/Данных недостаточно или история неустойчива/)).toBeVisible();
    await expect(qualification.getByText(/не вероятность покупки конкретного клиента/)).toBeVisible();
    await qualification.getByText("Проект эксперимента: telegram").click();
    await expect(qualification.getByText(/Не запущен: требуется проверка назначения вариантов/)).toBeVisible();
    await expect(qualification.getByText(/Текущий сценарий — 50%/)).toBeVisible();
    await expect(qualification.getByText("Проект эксперимента: vk")).toHaveCount(0);
    expect(followupKeys).toHaveLength(0);
    expect(draftKeys).toHaveLength(0);
    const draftPanel = qualification.getByLabel("Черновики экспериментов квалификации");
    await expect(draftPanel.getByText("Сохранённых экспериментов нет.")).toBeVisible();
    await draftPanel.getByRole("button", {name: "Подготовить сохранение черновика"}).click();
    await expect(draftPanel.getByText("Сохранить этот проект без запуска и расходов?")).toBeVisible();
    await draftPanel.getByRole("button", {name: "Отмена"}).click();
    expect(draftKeys).toHaveLength(0);
    await draftPanel.getByRole("button", {name: "Подготовить сохранение черновика"}).click();
    await draftPanel.getByRole("button", {name: "Подтвердить сохранение черновика"}).click();
    if (finalApproval === "delivered") {
      // Same ID and status are not sufficient: after an ambiguous response the
      // immutable plan must agree with the confirmed proposal, before claiming a saved draft.
      await expect(draftPanel.getByRole("status")).toContainText("Сохранение не подтверждено");
      await expect(draftPanel.getByText("Сохранённый черновик (не запущен)")).toHaveCount(0);
      await expect(draftPanel.getByRole("button", {name: "Подготовить сохранение черновика"})).toBeDisabled();
      forgedDraftReadback = false;
    } else {
      await expect(draftPanel.getByText("Сохранённый черновик (не запущен)")).toBeVisible();
      await expect(draftPanel.getByRole("status")).toContainText("Черновик сохранён и подтверждён сервером");
    }
    expect(draftKeys).toHaveLength(1);
    await metrics.getByRole("button", {name: "Проверить показатели"}).click();
    await expect(draftPanel.getByText("Сохранённый черновик (не запущен)")).toBeVisible();
    await draftPanel.getByText("Проверить сохранённый план").click();
    await expect(draftPanel.getByText(/Подтверждённых записей о назначении вариантов: 0; записей результатов: 0/)).toBeVisible();
    await expect(draftPanel.getByText(/Исторический набор совпал/)).toBeVisible();
    await draftPanel.getByText("Проект эксперимента: telegram").click();
    await expect(draftPanel.getByRole("button", {name: "Подготовить сохранение черновика"})).toHaveCount(0);
    // A new cohort must not create another overlapping draft or relabel the old evidence.
    proposalFingerprint = "c".repeat(64);
    draftRows[0].current_cohort = false;
    await metrics.getByRole("button", {name: "Проверить показатели"}).click();
    await draftPanel.getByText("Проверить сохранённый план").click();
    await expect(draftPanel.getByText(/Исторический набор изменился/)).toBeVisible();
    await draftPanel.getByText("Проект эксперимента: telegram").click();
    await expect(draftPanel.getByText(/Новый черновик заблокирован до его штатного завершения/)).toBeVisible();
    await expect(draftPanel.getByRole("button", {name: "Подготовить сохранение черновика"})).toHaveCount(0);
    expect(draftKeys).toHaveLength(1);
    await draftPanel.getByRole("button",{name:"Подготовить отмену черновика"}).click();
    await expect(draftPanel.getByText(/Отменить этот неисполненный черновик/)).toBeVisible();
    await draftPanel.getByRole("button",{name:"Не отменять"}).click();
    expect(discardKeys).toHaveLength(0);
    await draftPanel.getByRole("button",{name:"Подготовить отмену черновика"}).click();
    await draftPanel.getByRole("button",{name:"Подтвердить отмену черновика"}).click();
    await expect(draftPanel.getByText("Текущий статус: Отменён")).toBeVisible();
    await expect(draftPanel.getByRole("status")).toContainText(finalApproval === "delivered" ? "Отмена найдена в реестре" : "Черновик отменён и проверен в реестре");
    await expect(draftPanel.getByText(/Отменённый черновик нельзя запустить/)).toBeVisible();
    await expect(draftPanel.getByRole("button",{name:"Подготовить отмену черновика"})).toHaveCount(0);
    expect(discardKeys).toHaveLength(1);
    await draftPanel.getByRole("button",{name:"Подготовить сохранение черновика"}).click();
    await draftPanel.getByRole("button",{name:"Подтвердить сохранение черновика"}).click();
    await expect(draftPanel.getByText("Сохранённый черновик (не запущен)")).toBeVisible();
    await expect(draftPanel.getByText("Текущий статус: Отменён")).toBeVisible();
    expect(draftKeys).toEqual(["qualification-draft-"+"a".repeat(64),"qualification-draft-"+"c".repeat(64)+"-after-discard-1"]);
    await metrics.getByRole("button", {name: "Проверить показатели"}).click();
    await expect(draftPanel.getByText("Сохранённый черновик (не запущен)")).toBeVisible();
    await expect(draftPanel.getByText("Текущий статус: Отменён")).toBeVisible();
    expect(discardKeys).toHaveLength(1);
    await expect(metrics.getByText(/маржа и прибыль не рассчитаны/)).toBeVisible();
    return;
  }
  // The dedicated full onboarding experiment proves every validity/admission check.
  // The returning-owner experiment independently proves ambiguous writes and invalid readback.
  // Independent CRM and payment journeys begin with the same valid fixture,
  // never with a prior draft or message/approval state.
  metricsForeign = reviewMalformed = qualificationMalformed = proposalMalformed = false;
  if (phase === "followup") {
    await metrics.getByRole("button", {name: "Проверить показатели"}).click();
    const leadButton = panel.getByRole("button", { name: /telegram · new/ });
    await metrics.getByRole("button", {name: /Открыть обращение №/}).click();
    await expect(panel.getByRole("alert")).toContainText("единый актуальный контекст");
    await leadButton.click();
    advisoryStale = false;
    await leadButton.click();
    await expect(panel.getByText("Этап по подтверждённой истории: контакт подтверждён.")).toBeVisible();
    const work = panel.getByLabel("Работа с лидом");
    await work.getByLabel("Сообщение в исходный диалог").fill("Уточнить удобное время");
    const approve = work.getByRole("button", { name: "Запросить согласование" });
    await approve.click();
    await expect(work.getByRole("status")).toContainText("Результат неизвестен");
    await approve.click();
    await expect(work.getByRole("status")).toContainText("Сообщение не отправлено");
    expect(followupKeys).toEqual([followupKeys[0], followupKeys[0]]);
    expect(followupKeys[0]).toBeTruthy();
    expect(await page.evaluate(() => Object.values(sessionStorage).some((value) => value.includes("Уточнить удобное время")))).toBe(false);
    // Closing and reopening the lead must reconcile the previous request,
    // not create a new command. No message content is persisted in the browser.
    await leadButton.click();
    await expect(work).toHaveCount(0);
    await leadButton.click();
    await expect(work.getByLabel("Сообщение в исходный диалог")).toHaveValue("");
    await expect(approve).toBeDisabled();
    approvalStatus = finalApproval === "delivered" ? "approved" : "rejected";
    lookupForeign = true;
    await work.getByRole("button", { name: "Проверить очередь" }).click();
    await expect(work.getByRole("status")).toContainText("согласование пока не подтверждено");
    lookupForeign = false;
    await work.getByRole("button", { name: "Проверить очередь" }).click();
    if (finalApproval === "delivered") {
      await expect(work.getByRole("status")).toContainText("Провайдер подтвердил приём сообщения");
      await expect(approve).toBeDisabled();
      await work.getByRole("button", { name: "Подготовить новое сообщение" }).click();
      await expect(work.getByLabel("Сообщение в исходный диалог")).toBeEnabled();
    } else {
      await expect(work.getByRole("status")).toContainText("Согласование завершено без одобрения");
      await expect(approve).toBeDisabled();
      await work.getByRole("button", { name: "Подготовить новое сообщение" }).click();
      await expect(work.getByLabel("Сообщение в исходный диалог")).toHaveValue("");
      await expect(work.getByLabel("Сообщение в исходный диалог")).toBeEnabled();
      expect(followupKeys).toHaveLength(2); // Preparing is not a send or approval.
      await work.getByLabel("Сообщение в исходный диалог").fill("Новая явная заявка");
      await approve.click();
      await expect(work.getByRole("status")).toContainText("Сообщение не отправлено");
      expect(followupKeys).toHaveLength(3);
      expect(followupKeys[2]).not.toBe(followupKeys[0]);
    }
    expect(followupKeys).toHaveLength(finalApproval === "delivered" ? 2 : 3);
    return;
  }
  expect(followupKeys).toHaveLength(0);
  expect(draftKeys).toHaveLength(0);
  expect(created).toHaveLength(0);
  advisoryStale = false;
  const leadButton = panel.getByRole("button", { name: /telegram · new/ });
  await leadButton.click();
  await expect(panel.getByText("Этап по подтверждённой истории: контакт подтверждён.")).toBeVisible();
  await leadButton.click();
  await expect(panel.getByLabel("Работа с лидом")).toHaveCount(0);
  const submit = panel.getByRole("button", { name: "Создать заказ и счёт" });
  await expect(submit).toBeDisabled();
  await panel.getByLabel("Обращение клиента").selectOption(lead.lead_id);
  await panel.getByLabel("Товар, услуга или опубликованная платная программа").selectOption(program.id);
  await expect(panel.getByLabel("Предложение с проверенной серверной ценой"))
    .toContainText("890");
  await panel.getByLabel("Предложение с проверенной серверной ценой")
    .selectOption(offer.offer_id);
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect(panel.getByRole("alert")).toContainText("Создание счёта не завершено");
  expect(created).toHaveLength(1);
  await submit.click();
  await expect(panel.getByRole("status")).toContainText("Заказ и счёт сохранены");
  expect(seenKeys).toHaveLength(2);
  expect(seenKeys[0]).toBe(seenKeys[1]);
  expect(created).toHaveLength(1);
  await expect(panel.getByText("Счёт выставлен, оплата не подтверждена")).toBeVisible();
  await panel.getByRole("button", { name: "Получить ссылку PSP" }).click();
  await expect(panel.getByRole("alert")).toContainText("Checkout недоступен");
  await expect(panel.getByRole("link", { name: "Перейти к защищённой оплате" })).toHaveCount(0);
  unsafeCheckout = false;
  await panel.getByRole("button", { name: "Получить ссылку PSP" }).click();
  const paymentLink = panel.getByRole("link", { name: "Перейти к защищённой оплате" });
  await expect(paymentLink).toHaveAttribute("href", "https://payments.example.test/pay");
  await expect(paymentLink).toHaveAttribute("rel", "noopener noreferrer");
  await expect(panel.getByText(/Пока сервер не подтвердил PSP и исполнение/)).toBeVisible();
  await panel.getByRole("button", { name: "Сверить платёж с PSP" }).click();
  await expect(panel.getByRole("status")).toContainText("PSP не подтвердил окончательную оплату");
  await expect(panel.getByText("Счёт выставлен, оплата не подтверждена")).toBeVisible();
  providerSettled = true;
  await panel.getByRole("button", { name: "Сверить платёж с PSP" }).click();
  await expect(panel.getByRole("status")).toContainText("PSP-платёж подтверждён");
  await expect(panel.getByText("Оплата подтверждена, возврат не обнаружен")).toBeVisible();
  await expect(panel.getByRole("link", { name: "Перейти к защищённой оплате" })).toHaveCount(0);
  await expect(submit).toBeDisabled();
  await panel.getByRole("button", { name: "Обновить" }).click();
  await expect(panel.getByText("Оплата подтверждена, возврат не обнаружен")).toBeVisible();
  const lineage = panel.getByLabel("Доказательства коммерческого результата");
  await lineage.getByRole("button", {name: "Проверить атрибуцию"}).click();
  await expect(lineage.getByText(/корреляция, не причинная связь/)).toBeVisible();
  await expect(lineage.getByText(/Обучение не разрешено/)).toBeVisible();
  await expect(lineage.getByText("Подтверждённое исходное обращение: telegram.")).toBeVisible();
  await expect(lineage.getByText(/Платёж по связанному заказу: .*890/)).toBeVisible();
  await expect(lineage.getByText(/Маржа и прибыль не рассчитаны/)).toBeVisible();
  await expect(lineage.getByText(/Конверсия не отправлена в рекламный кабинет/)).toBeVisible();
  await metrics.getByRole("button", {name: "Проверить показатели"}).click();
  await expect(metrics.getByText(/Заказов с актуальной подтверждённой готовностью: 1/)).toBeVisible();
  providerRefunded = true;
  created[0].status = "fulfilled";
  await panel.getByRole("button", { name: "Сверить платёж с PSP" }).click();
  await expect(panel.getByRole("status")).toContainText("PSP подтвердил возврат");
  await expect(panel.getByText("Отмечен исполненным · Актуальность оплаты не подтверждена (возврат, спор или проверка)")).toBeVisible();
  await expect(panel.getByText("Оплата подтверждена, возврат не обнаружен")).toHaveCount(0);
  await metrics.getByRole("button", {name: "Проверить показатели"}).click();
  await expect(metrics.getByText(/Исторически подтверждённых оплат: 1/)).toBeVisible();
  await expect(metrics.getByText(/Заказов с актуальной подтверждённой готовностью: 0/)).toBeVisible();
  const review = metrics.getByLabel("Причины блокировки коммерческого результата");
  await review.getByText("Актуальность оплаты не подтверждена (возврат, спор или проверка): 1", {exact: true}).click();
  await expect(review.getByText(/Подтверждённые оплаты в этой группе: .*890/)).toBeVisible();
  await expect(review.getByText(/не доказанная потеря денег/)).toBeVisible();
  await review.getByRole("button", {name: "Проверить заказ № -fixture"}).click();
  await expect(lineage.getByText(/Полный актуальный результат не подтверждён/)).toBeVisible();
  await expect(lineage.getByText(/Историческая сумма не подтверждает текущую пригодность оплаты/)).toBeVisible();
  await expect(lineage.getByText("Подтверждённое исходное обращение: telegram.")).toBeVisible();
  await expect(lineage.getByText(/Конверсия не отправлена в рекламный кабинет/)).toBeVisible();

  expect(reconcileAttempts).toBe(3);
  // A credited invoice has a historical gross capture, not a fresh payment.
  providerCredited = true;
  created[0].invoice_status = "credited";
  created[0].payment_readiness_reason = "invoice_not_paid";
  await panel.getByRole("button", { name: "Обновить" }).click();
  await expect(panel.getByText(/Счёт кредитован; историческая оплата подтверждена. Сумма возврата не установлена./)).toBeVisible();
  await panel.getByRole("button", { name: "Сверить платёж с PSP" }).click();
  await expect(panel.getByRole("status")).toContainText("Размер возврата и чистая выручка не подтверждены");
  await expect(panel.getByText(/Оплата подтверждена, возврат не обнаружен/)).toHaveCount(0);
  expect(reconcileAttempts).toBe(4);
  created[0].strict_capture_verified = false;
  await panel.getByRole("button", { name: "Проверить атрибуцию и экономику" }).click();
  await expect(panel.getByText(/Режим исторической оплаты не установлен:/)).toBeVisible();
  await expect(panel.getByText(/Исторически получено:/)).toHaveCount(0);
  await panel.getByRole("button", { name: "Обновить" }).click();
  await expect(panel.getByText(/Историческая оплата; требуется сверка боевого режима PSP/)).toBeVisible();
  providerRefundVerified = true;
  await panel.getByRole("button", { name: "Сверить платёж с PSP" }).click();
  await expect(panel.getByRole("status")).toContainText("Подтверждённые возвраты по этому платежу");
  await expect(panel.getByRole("status")).toContainText("Получено за вычетом этих возвратов");
  await expect(panel.getByRole("status")).toContainText("Без учёта комиссий и иных расходов");
  await expect(panel.getByRole("status")).not.toContainText("Размер возврата и чистая выручка не подтверждены");
  expect(reconcileAttempts).toBe(5);
  await panel.getByRole("button", { name: "Проверить атрибуцию и экономику" }).click();
  await expect(panel.getByText(/Исторически получено:/)).toBeVisible();
  await expect(panel.getByText(/Режим исторической оплаты не установлен:/)).toHaveCount(0);
  expect(checkoutAttempts).toBe(2);
  if (await salesLink.isVisible()) await salesLink.click();
  else await page.getByText("Открыть предложения и записи", {exact: true}).click();
  await expect(page.getByRole("heading", {name: "Предложения и записи"})).toBeVisible();
  if (await financeNav.isVisible()) await financeNav.click();
  await expect(panel.getByLabel("Товар, услуга или опубликованная платная программа").locator('option[value="offering:blocked-offering"]')).toHaveAttribute("disabled","");
  await panel.getByLabel("Товар, услуга или опубликованная платная программа").selectOption("offering:fixture-offering");
  await panel.getByLabel("Предложение с проверенной серверной ценой").selectOption("fixture-offering");
  await submit.click();
  await expect(panel.getByRole("status")).toContainText("Заказ и счёт сохранены");
  await expect(panel.getByText("Оплата и исполнение пока не подключены для этого предложения. Счёт не означает подтверждённую продажу.")).toBeVisible();
  expect(created).toHaveLength(2);
  expect(created[1].paid_minor).toBe(0);
  expect(checkoutAttempts).toBe(2);
  expect(reconcileAttempts).toBe(5);
  expect(capturedAuthorization).toBeGreaterThan(0);
  const leaked = await page.evaluate(() =>
    [...Object.entries(localStorage), ...Object.entries(sessionStorage)]
      .some(([key, value]) => (key + value).includes("ak_")));
  expect(leaked).toBe(false);
}
// Separate owner operations each start from a fresh signed context. No test
// depends on another test, and each stateful operation retains its full sequence.
test("owner validates commercial evidence and creates, cancels and replaces a confirmed experiment draft", async ({ page }, info) => {
  await exerciseSale(page, info, "rejected", "experiment");
});
test("owner recovers ambiguous experiment save and cancellation without duplicate execution", async ({ page }, info) => {
  await exerciseSale(page, info, "delivered", "experiment");
});
test("owner reconciles rejected CRM follow-up before preparing a distinct request", async ({ page }, info) => {
  await exerciseSale(page, info, "rejected", "followup");
});
test("owner reconciles provider-confirmed CRM follow-up without claiming recipient delivery", async ({ page }, info) => {
  await exerciseSale(page, info, "delivered", "followup");
});
test("owner quotes, creates and recovers a canonical sale through PSP and refund without inventing revenue", async ({ page }, info) => {
  await exerciseSale(page, info, "rejected", "payment");
});
test("owner reconciles separately scoped currency evidence without stale profit claims", async ({ page }, info) => {
  await exerciseSale(page, info, "rejected", "reconciliation");
});

test("owner does not repeat growth review actions omitted from bounded history", async ({ page }, info) => {
  await exerciseSale(page, info, "rejected", "growth-completion");
});
