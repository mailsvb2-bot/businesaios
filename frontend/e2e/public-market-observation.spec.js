import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import path from "node:path";
import {createHash} from "node:crypto";

// The select's value identifies the complete owner/revision/evidence/loss
// snapshot, not merely its opportunity ID. Check the actual visible choice
// and its independently determined identity; a stale selection must not
// silently move to another snapshot.
const exactOption = (actor, hints) => JSON.stringify([actor,hints.market_opportunity_id,hints.market_review_revision,
  hints.market_evidence_id,hints.review_key,hints.market_source_url,hints.loss_stage,hints.loss_count,hints.lead_count]);
const chooseExact = async (control, actor, hints) => {
  const identity = exactOption(actor, hints);
  await expect(control.locator("option").filter({hasText:hints.market_source_url + " — " + hints.research_focus})).toHaveCount(1);
  await control.selectOption({label:hints.market_source_url + " — " + hints.research_focus});
  await expect(control).toHaveValue(identity);
};
const readMarket = async (page, market) => {
  const response = page.waitForResponse(r => r.url().endsWith("/api/business-workspace/acquisition/market-observations") && r.request().method() === "GET");
  await market.getByRole("button", {name:"Показать наблюдения"}).click();
  const receipt = await response;
  expect(receipt.status()).toBe(200);
  return receipt.json();
};
const marketHints = (snapshot, selection, owner) => {
  expect(snapshot.tenant_id).toBe(owner.tenant_id);
  expect(snapshot.business_id).toBe(owner.business_id);
  expect(snapshot.buyer_demand_verified).toBe(false);
  expect(snapshot.write_actions_enabled).toBe(false);
  const rows=snapshot.opportunities.filter(row => row.action_hints.market_opportunity_id===selection.market_opportunity_id);
  expect(rows).toHaveLength(1);
  expect(rows[0].actor_id).toBe(owner.user_id);
  expect(rows[0].action_hints).toMatchObject(selection);
  expect(rows[0].action_hints).toMatchObject({loss_stage:"qualified",loss_count:12,lead_count:40,advisory_only:true,budget_minor:0,external_writes:false,buyer_demand_verified:false,scope:"BUSINESS"});
  const hints=rows[0].action_hints;
  expect(hints.review_key).toBe(`market:${hints.market_evidence_id}:${hints.market_opportunity_id}:${hints.market_review_revision}:${hints.loss_stage}:${hints.loss_count}:${hints.lead_count}`);
  return hints;
};

// UI contract fixture when running the canonical five-browser matrix.
// The same scenario can run against the actual API with only its public
// provider HTTP transport substituted; no paid or live commercial action.
test("owner reads scoped public market evidence without inventing buyer demand", async ({ page }, info) => {
  const slug = info.project.name.replace(/[^a-z0-9]/gi, "-").toLowerCase();
  // Hold a real authenticated analytics read while the replay is prepared.
  // Its loading banner can move the market form between mouse down and up.
  // The actual API response is not altered; the existing market fixture still
  // controls only its own synthetic transport outcomes.
  let releaseAnalytics = () => {}, analyticsFetched = Promise.resolve();
  let releaseDiscovery = () => {}, discoveryFetched = Promise.resolve();
  if (process.env.BAIOS_MARKET_REAL_GROWTH !== "1" && process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") {
    let fetchedAnalytics;
    const analyticsGate = new Promise(resolve => { releaseAnalytics = resolve; });
    analyticsFetched = new Promise(resolve => { fetchedAnalytics = resolve; });
    await page.route("**/api/analytics/dashboard/**", async route => {
      const response = await route.fetch();
      expect(response.status()).toBe(200);
      fetchedAnalytics();
      await analyticsGate;
      await route.fulfill({response});
    });
    // Independently hold a real earlier-panel read to expose stale pre-down
    // coordinates without replacing its response or touching provider data.
    let fetchedDiscovery;
    const discoveryGate = new Promise(resolve => { releaseDiscovery = resolve; });
    discoveryFetched = new Promise(resolve => { fetchedDiscovery = resolve; });
    await page.route("**/api/business-workspace/discovery", async route => {
      const response = await route.fetch();
      expect(response.status()).toBe(200);
      fetchedDiscovery();
      await discoveryGate;
      await route.fulfill({response});
    });
    page.on('close', () => { releaseAnalytics(); releaseDiscovery(); });
  }
  await page.goto("/");
  await page.getByLabel("Название бизнеса").fill("Market observation " + slug);
  await page.getByLabel("Email владельца").fill("market-" + slug + "@example.test");
  await page.getByLabel("Сфера").fill("services");
  await page.getByLabel("Город").fill("Test");
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Больше клиентов/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Продолжить/ }).click();
  await page.getByRole("button", { name: /Советник/ }).click();
  const response = page.waitForResponse(r => r.url().includes("/api/public-site/cta/start") && r.request().method() === "POST");
  await page.getByRole("button", { name: /Создать мой ClientPlatform/ }).click();
  const ownerResponse = await response;
  expect(ownerResponse.status()).toBe(200);
  const owner = await ownerResponse.json();
  const openSection = async (label) => {
    const link = page.getByRole("navigation", {name:"Разделы кабинета"}).getByRole("link",{name:label,exact:true});
    const button = page.getByRole("button",{name:label,exact:true});
    if (await link.isVisible().catch(()=>false)) await link.click();
    else if (await button.isVisible().catch(()=>false)) await button.click();
  };
  if (process.env.BAIOS_MARKET_REAL_GROWTH === "1") {
    const root = process.env.BAIOS_E2E_RUNTIME_DIR;
    const providerKind = process.env.BAIOS_MARKET_REAL_PROVIDER || "github";
    expect(["github", "ted"]).toContain(providerKind);
    const selection = JSON.parse(execFileSync(process.env.BAIOS_E2E_PYTHON || "python",
      [path.resolve("../tests/market_intelligence/seed_browser_market_journey.py"), root, owner.tenant_id, owner.business_id, owner.user_id, providerKind],
      {env:{...process.env,PYTHONPATH:path.resolve("..")},encoding:"utf8"}).trim().split("\n").at(-1));
    await openSection("Реклама");
    const market = page.getByRole("region", {name:"Наблюдения открытого рынка"});
    const firstMarket = await readMarket(page, market);
    const choose = market.getByLabel("Выберите приоритетную тему исследования");
    await expect(choose.locator("option")).toHaveCount(3);
    await expect(market.getByRole("button",{name:"Сохранить гипотезу через DecisionCore"})).toHaveCount(0);
    const hints = marketHints(firstMarket, selection, owner);
    await chooseExact(choose, owner.user_id, hints);
    const selectedSource = providerKind === "ted" ? "https://ted.europa.eu/en/notice/30945-2017/html" : "https://github.com/example/appointments";
    await expect(market.getByText("Выбранный источник: " + selectedSource)).toBeVisible();
    const completed = page.waitForResponse(r => r.url().endsWith("/api/actions/execute") && r.request().postDataJSON().action_type === "growth_strategy_generate@v1");
    await market.getByRole("button",{name:"Сохранить гипотезу через DecisionCore"}).click();
    const receipt = await completed;
    expect(receipt.status()).toBe(200);
    expect((await receipt.json()).status).toBe("verified");
    expect(receipt.request().postDataJSON().payload.goal).toEqual({...selection,constraints:[hints.review_key]});
    const key="market-funnel-"+createHash("sha256").update(hints.review_key).digest("hex");
    expect(receipt.request().headers()["x-action-id"]).toBe(key);
    expect(receipt.request().headers()["x-idempotency-key"]).toBe(key);
    await expect(market.getByRole("status")).toContainText("Гипотеза сохранена");
    await page.reload();
    await openSection("Реклама");
    const reread = await readMarket(page, market);
    await chooseExact(choose, owner.user_id, marketHints(reread, selection, owner));
    await expect(market.getByRole("status")).toContainText("Гипотеза сохранена");
    await choose.selectOption({label:(providerKind === "ted" ? "https://ted.europa.eu/en/notice/30946-2017/html" : "https://github.com/example/newer") + " — customer_need"});
    await expect(market.getByRole("button",{name:"Сохранить гипотезу через DecisionCore"})).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
    return;
  }
  let requests = 0;
  let firstKey = null;
  let qualificationAttempts = 0;
  let reviewAttempts = 0;
  const revision = n => "opportunity:" + String(n).repeat(64);
  let storedCandidate = null;
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") {
    await page.route("**/api/business-workspace/discovery/public-market-candidates", async route => {
      if (route.request().method() === "GET") return route.fulfill({ json: {
        tenant_id: owner.tenant_id, business_id: owner.business_id, candidates: storedCandidate ? [storedCandidate] : []
      }});
      const body = route.request().postDataJSON();
      expect(route.request().headers()["x-api-key"]).toBe(owner.owner_session.api_key);
      if (body.confirmed_review === true) {
        expect(body).toEqual({opportunity_id: storedCandidate.opportunity.opportunity_id,
          expected_revision: storedCandidate.revision, review_decision: reviewAttempts ? "archive" : "prioritize", confirmed_review: true});
        reviewAttempts++;
        storedCandidate = {...storedCandidate, revision: revision(reviewAttempts + 1), review: {
          ingress: "public_market_owner_review", expected_revision: body.expected_revision,
          review_decision: body.review_decision, observation_id: storedCandidate.source.observation_id},
          opportunity: {...storedCandidate.opportunity, stage_key: "research_prioritized",
            lifecycle_status: body.review_decision === "archive" ? "archived" : "active"}};
        if (reviewAttempts === 1) return route.abort("connectionreset");
        return route.fulfill({json: storedCandidate});
      }
      expect(body).toEqual({ query: "appointment scheduling", observation_key: firstKey,
        observation_id: "verified-source-2", source_url: "https://github.com/example/appointments",
        confirmed_research_candidate: true, research_focus: "customer_need" });
      qualificationAttempts++;
      storedCandidate = {revision: revision(1), review: null, opportunity: {tenant_id: owner.tenant_id, business_id: owner.business_id,
        opportunity_id: "synthetic-market-research", source_kind: "public_repository_activity",
        stage_key: "research_candidate", lifecycle_status: "active", expected_value_minor: null, currency: null},
        source: {ingress: "public_market_owner_qualification", owner_confirmed: true, query: body.query,
          observation_id: body.observation_id, url: body.source_url, research_focus: body.research_focus, title: "example/appointments",
          observed_at: "2026-12-23T21:00:00Z"}};
      if (qualificationAttempts === 1) return route.abort("connectionreset");
      return route.fulfill({json: storedCandidate});
    });
    await page.route("**/api/business-workspace/discovery/public-market-observations", async route => {
      const request = route.request();
      const body = request.postDataJSON();
      expect(request.headers()["x-api-key"]).toBe(owner.owner_session.api_key);
      expect(request.headers()["x-idempotency-key"]).toBeTruthy();
      expect(Object.keys(body).sort()).toEqual(["confirmed_public_query", "query"]);
      expect(body.confirmed_public_query).toBe(true);
      requests++;
      if (body.query === "appointment scheduling") {
        if (firstKey === null) {
          firstKey = request.headers()["x-idempotency-key"];
          return route.abort("connectionreset"); // saved server response lost before owner saw it
        }
        expect(request.headers()["x-idempotency-key"]).toBe(firstKey);
      }
      if (body.query === "unavailable public project") return route.fulfill({ status: 502, json: { detail: "public_market_observation_unavailable" } });
      const empty = body.query === "empty public project";
      return route.fulfill({ status: 200, json: {
        tenant_id: owner.tenant_id, business_id: owner.business_id, query: body.query,
        provider: "github_open_products", status: "verified_observation",
        summary: { evidence_kind: "public_repository_activity", observed_at: "2026-12-23T21:00:00Z",
          observation_replayed: body.query === "appointment scheduling", matching_public_repositories: empty ? 0 : 1, sample_limited: false,
          interpretation: "developer activity, not buyers, sales or market size" },
        records: empty ? [] : [{ title: "example/appointments", url: "https://github.com/example/appointments",
          description: "Public project", stars: 12, forks: 3 }],
        observation_id: "verified-source-" + requests, commercial_action_executed: false, ad_spend: false
      } });
    });
  }
  const routeButton = page.getByRole("button", { name: "ИИ", exact: true });
  if (await routeButton.isVisible().catch(() => false)) await routeButton.click();
  const card = page.locator(".public-market-card");
  await expect(card).toBeVisible();
  await expect(card.getByText(/не число покупателей/)).toBeVisible();
  const button = card.getByRole("button", { name: "Получить рыночные наблюдения" });
  const input = card.getByLabel("Публичная тема поиска");
  const confirm = card.getByRole("checkbox");
  await expect(button).toBeDisabled();
  await input.fill("appointment scheduling");
  await expect(button).toBeDisabled();
  await confirm.check();
  // Local confirmation is still a real user gesture, not a provider action.
  // An unrelated panel may reflow after pointerdown. Exercise the original
  // target on the live form, without retrying its click or changing consent.
  if (!info.project.use.hasTouch) {
    await confirm.uncheck();
    await expect(button).toBeDisabled();
    // Keyboard activation stays explicit; a drag outside must not confirm.
    await confirm.focus();
    await confirm.press("Space");
    await expect(confirm).toBeChecked();
    await confirm.press("Space");
    await expect(confirm).not.toBeChecked();
    await confirm.scrollIntoViewIfNeeded();
    const drag = await confirm.boundingBox();
    expect(drag).toBeTruthy();
    const viewport = page.viewportSize();
    const from = {x:drag.x + drag.width/2,y:drag.y + drag.height/2};
    const outsideY = drag.y > 10 ? drag.y - 8 : Math.min(viewport.height - 1,drag.y + drag.height + 8);
    expect(outsideY < drag.y || outsideY > drag.y + drag.height).toBe(true);
    await page.mouse.move(from.x,from.y);
    await page.mouse.down();
    await page.mouse.move(from.x,outsideY);
    await page.mouse.up();
    await expect(confirm).not.toBeChecked();
    await expect(button).toBeDisabled();
    expect(requests).toBe(0);
    await confirm.scrollIntoViewIfNeeded();
    await confirm.click({trial:true});
    const initial = await confirm.boundingBox();
    expect(initial).toBeTruthy();
    const x = initial.x + initial.width / 2, y = initial.y + initial.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    try {
      await card.evaluate(node => { node.style.transform = "translateY(96px)"; });
      const shifted = await confirm.boundingBox();
      expect(Math.abs(shifted.y - initial.y)).toBeGreaterThan(80);
      await page.mouse.up();
      await expect(confirm).toBeChecked();
      await expect(button).toBeEnabled();
    } finally {
      await card.evaluate(node => { node.style.transform = ""; });
    }
  }
  await button.click();
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") {
    await expect(card.getByRole("alert")).toContainText("Повтор проверит тот же запрос");
    await expect(card.locator(".public-market-result")).toHaveCount(0);
    expect(requests).toBe(1);
    await analyticsFetched;
    const loading = page.getByText("Собираем факты из канонических данных бизнеса…");
    await expect(loading).toBeVisible();
    await expect(button).toBeEnabled();
    await page.evaluate(() => {
      window.__marketInputTrace = [];
      for (const type of ["pointerdown", "pointerup", "click", "submit"]) document.addEventListener(type, event => {
        window.__marketInputTrace.push({type, target:event.target.closest('button')?.textContent?.trim() || event.target.tagName});
      }, true);
    });
    const pointerTarget = "Получить рыночные наблюдения";
    const hitAt = ({x,y}) => page.evaluate(({x,y}) => document.elementFromPoint(x,y)?.closest('button')?.textContent?.trim() || "other", {x,y});
    // A CSS box is half-open. Compare the actual raster pixel centers, not
    // raw fractional CSS bounds or a fixed epsilon: at DPR 1, the bottom
    // edge 720.4375 has no pixel center beyond a 720px viewport; at DPR 2 it
    // would clip the center at 720.25 and must be repositioned.
    const pixelBoundary = (coordinate,dpr) => Math.ceil(coordinate*dpr-.5);
    const axisFullyVisible = (start,end,extent,dpr) =>
      pixelBoundary(start,dpr)>=0 && pixelBoundary(end,dpr)<=pixelBoundary(extent,dpr);
    const geometryCases = [
      [0,720.4375,720,1,true], [0,720.5,720,1,true], [0,720.5001,720,1,false],
      [-.4999,720,720,1,true], [-.5,720,720,1,false],
      [0,720.4375,720,2,false], [0,720.2499,720,2,true], [0,720.2501,720,2,false],
      [-.2499,720,720,2,true], [-.2501,720,720,2,false],
      [0,720+1/6-.0001,720,3,true], [0,720+1/6+.0001,720,3,false],
      [0,720.3999,720,1.25,true], [0,720.4001,720,1.25,false]
    ];
    for (const [start,end,extent,dpr,expected] of geometryCases)
      expect(axisFullyVisible(start,end,extent,dpr),JSON.stringify({start,end,extent,dpr})).toBe(expected);
    const readGeometry = (mousePoint = null) => button.evaluate((node, mousePoint) => {
      const rect = node.getBoundingClientRect();
      const box = {x:rect.x,y:rect.y,width:rect.width,height:rect.height};
      const viewport = {width:innerWidth,height:innerHeight,dpr:devicePixelRatio};
      const point = mousePoint || {x:box.x+box.width/2,y:box.y+box.height/2};
      const actual = document.elementFromPoint(point.x,point.y)?.closest("button");
      return {box,viewport,point,hit:actual === node};
    }, mousePoint);
    const fits = (box,v) => axisFullyVisible(box.x,box.x+box.width,v.width,v.dpr)
      && axisFullyVisible(box.y,box.y+box.height,v.height,v.dpr);
    // Actionability, viewport, box and hit may change between async commands.
    // Only reacquire before down, under the same ten-second actionability
    // budget. The drag/down/up and single-submit assertions are never retried.
    const acquirePointer = async (afterSample = null) => {
      const deadline = Date.now()+10000;
      const remaining = () => Math.max(1,deadline-Date.now());
      let last = null;
      do {
        await button.scrollIntoViewIfNeeded({timeout:remaining()});
        await button.click({trial:true,timeout:remaining()}); // no click yet
        const initial = await readGeometry();
        last = initial;
        expect(Number.isFinite(initial.viewport.dpr)&&initial.viewport.dpr>0).toBe(true);
        if (!fits(initial.box,initial.viewport)) {
          await button.evaluate(node => node.scrollIntoView({block:"center",inline:"nearest",behavior:"instant"}));
          continue; // reacquire actual geometry before any mouse action
        }
        if (!initial.hit) continue;
        if (afterSample) { const release = afterSample; afterSample = null; await release(initial); }
        await page.mouse.move(initial.point.x,initial.point.y);
        // Read live geometry AND hit in a single browser task, after the move.
        // Hover/scroll/unrelated owner reads may invalidate the old box.
        const live = await readGeometry(initial.point);
        last = {initial,live};
        const {box,viewport,point} = live;
        if (!live.hit || !fits(box,viewport)) continue;
        expect(Number.isFinite(viewport.dpr)&&viewport.dpr>0).toBe(true);
        expect(fits(box,viewport),JSON.stringify(last)).toBe(true);
        const distance = box.height+16;
        const dragEnd = {x:point.x,y:point.y+distance<viewport.height?point.y+distance:point.y-distance};
        expect(box.height).toBeGreaterThanOrEqual(44);
        expect(box.width).toBeGreaterThanOrEqual(44);
        expect(point.x).toBeGreaterThanOrEqual(0);
        expect(point.y).toBeGreaterThanOrEqual(0);
        expect(point.x).toBeLessThan(viewport.width);
        expect(point.y).toBeLessThan(viewport.height);
        expect(dragEnd.x).toBeLessThan(viewport.width);
        expect(dragEnd.y).toBeGreaterThanOrEqual(0);
        expect(dragEnd.y).toBeLessThan(viewport.height);
        expect(dragEnd.y<box.y||dragEnd.y>box.y+box.height).toBe(true);
        expect(live.hit,JSON.stringify(last)).toBe(true);
        return {box,...point,dragEnd};
      } while (Date.now()<deadline);
      throw new Error("could not acquire a fully visible physical pointer target: "+JSON.stringify(last));
    };
    const expectPointerDown = async (geometry) => {
      const trace = await page.evaluate(() => window.__marketInputTrace);
      expect(trace.at(-1), JSON.stringify(geometry)).toEqual({type:"pointerdown", target:pointerTarget});
    };
    let previousOverflowAnchor = null;
    try {
      // A real physical drag outside the initial hit must not submit or retry.
      const drag = await acquirePointer();
      await page.mouse.down();
      await expectPointerDown({drag});
      await page.mouse.move(drag.dragEnd.x, drag.dragEnd.y);
      await page.mouse.up();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      expect(requests).toBe(1);
      const dragEvents = await page.evaluate(() => window.__marketInputTrace);
      expect(dragEvents.filter(event => event.type === "submit")).toHaveLength(0);
      const afterDrag = await button.boundingBox();
      expect(afterDrag).toBeTruthy();
      // Natural scrolling, focus and layout can move the target between
      // independent gestures. Record the old hit, but reacquire regardless.
      const previousHit = await hitAt(drag);
      await page.evaluate(() => { window.__marketInputTrace = []; });
      await discoveryFetched;
      // For both deliberately released reads, disable native anchoring so the
      // test can observe the real layout change instead of a fixed screenshot.
      previousOverflowAnchor = await page.evaluate(() => {
        const style = document.documentElement.style;
        const previous = {value:style.getPropertyValue("overflow-anchor"), priority:style.getPropertyPriority("overflow-anchor")};
        style.setProperty("overflow-anchor", "none");
        return previous;
      });
      const {box:before,x,y} = await acquirePointer(async ({box,point}) => {
        const discovery = page.locator(".discovery-panel");
        const visible = await discovery.isVisible();
        releaseDiscovery();
        await expect(discovery.getByText("Загружаем факты…")).toHaveCount(0);
        if (visible) {
          const moved = await button.boundingBox();
          expect(Math.abs(moved.y-box.y),JSON.stringify({box,moved})).toBeGreaterThan(box.height);
          expect(await hitAt(point)).not.toBe(pointerTarget);
        }
      });
      await page.mouse.down();
      await expectPointerDown({drag,afterDrag,previousHit,replay:{box:before,x,y}});
      expect(requests).toBe(1); // pointerdown alone never executes a request
      releaseAnalytics();
      await expect(loading).toHaveCount(0);
      const after = await button.boundingBox();
      expect(Math.abs(after.y-before.y), JSON.stringify({before,after})).toBeGreaterThan(1);
      expect(await hitAt({x,y})).not.toBe(pointerTarget);
      const replay = page.waitForResponse(r => r.url().endsWith("/api/business-workspace/discovery/public-market-observations") && r.request().method() === "POST", {timeout:10000});
      await page.mouse.up();
      const [receipt] = await Promise.all([replay, expect(card.getByText(/сохранённый результат/)).toBeVisible()]);
      expect(receipt.status()).toBe(200);
      expect(receipt.request().headers()["x-idempotency-key"]).toBe(firstKey);
      expect((await receipt.json()).summary.observation_replayed).toBe(true);
      expect(requests).toBe(2);
      const events = await page.evaluate(() => window.__marketInputTrace);
      expect(events.filter(event => event.type === "click" && event.target === "Получить рыночные наблюдения")).toHaveLength(1);
      expect(events.filter(event => event.type === "submit" && event.target === "FORM")).toHaveLength(1);
    } finally {
      releaseAnalytics(); releaseDiscovery();
      if (previousOverflowAnchor !== null && !page.isClosed()) {
        await page.evaluate(previous => {
          const style = document.documentElement.style;
          if (previous.value) style.setProperty("overflow-anchor", previous.value, previous.priority);
          else style.removeProperty("overflow-anchor");
        }, previousOverflowAnchor);
      }
      // The deliberately held analytics read belongs only to the replay
      // gesture. Later independent reload must use the ordinary API route.
      await page.unroute("**/api/analytics/dashboard/**");
      await page.unroute("**/api/business-workspace/discovery");
    }
  }
  await expect(card.getByText("Подтверждённое наблюдение · GitHub")).toBeVisible();
  await expect(card.getByRole("link", { name: "example/appointments" })).toHaveAttribute("href", "https://github.com/example/appointments");
  await expect(card.getByText(/Звёзды: 12 · форки: 3/)).toBeVisible();
  const qualification = card.getByRole("button", {name: "Сохранить для проверки"});
  await expect(qualification).toBeDisabled();
  await card.getByLabel("Цель проверки").selectOption("customer_need");
  await qualification.click();
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") {
    await expect(card.getByRole("alert")).toContainText("Сохранение не подтверждено");
    await qualification.click();
  }
  await expect(card.getByText("Сохранённые темы для проверки")).toBeVisible();
  await expect(card.getByText(/Проверка потребности клиентов · appointment scheduling/)).toBeVisible();
  await expect(card.getByText(/не лиды и не прогноз выручки/)).toBeVisible();
  await expect(qualification).toBeDisabled();
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") expect(qualificationAttempts).toBe(2);
  const prioritize = card.getByRole("button", {name: "В приоритет исследования", exact: true});
  await prioritize.click();
  await card.getByRole("button", {name: "Не менять"}).click();
  await expect(card.getByText("Тема сохранена · не подтверждена коммерчески")).toBeVisible();
  await prioritize.click();
  await expect(card.getByRole("group", {name: "Подтверждение решения исследования"})).toContainText("не подтверждает спрос");
  await card.getByRole("button", {name: "Подтвердить решение"}).click();
  await expect(card.getByText("Приоритет исследования · не подтверждена коммерчески")).toBeVisible();
  await expect(card.getByText("Подтверждённое решение: В приоритет исследования")).toBeVisible();
  await expect(prioritize).toHaveCount(0);
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") {
    const saved = new Set(); let growthRequests = 0;
    const candidates = [
      {market_opportunity_id:"newer-research", market_review_revision:revision(3), market_evidence_id:"newer-evidence", market_source_url:"https://github.com/example/newer"},
      {market_opportunity_id:storedCandidate.opportunity.opportunity_id, market_review_revision:storedCandidate.revision, market_evidence_id:"older-evidence", market_source_url:storedCandidate.source.url},
      {market_opportunity_id:"ted-research", market_review_revision:revision(4), market_evidence_id:"ted-evidence", market_source_url:"https://ted.europa.eu/en/notice/30945-2017/html"}
    ];
    const hintsFor = row => ({...row,advisory_only:true,budget_minor:0,external_writes:false,buyer_demand_verified:false,scope:"BUSINESS",loss_stage:"qualified",loss_count:12,lead_count:40,minimum_sample:30,
      research_focus:"customer_need",review_key:`market:${row.market_evidence_id}:${row.market_opportunity_id}:${row.market_review_revision}:qualified:12:40`});
    await page.route("**/api/business-workspace/acquisition/market-observations", route => route.fulfill({json:{
      tenant_id:owner.tenant_id,business_id:owner.business_id,buyer_demand_verified:false,write_actions_enabled:false,
      observations:candidates.map(row => row.market_evidence_id === "ted-evidence" ? ({
        evidence_id:row.market_evidence_id,query:"CPV 30000000",
        summary:{evidence_kind:"public_procurement_notice",observed_at:"2026-12-23T21:00:00Z",matching_public_notices:1},
        notices:[{external_id:"30945-2017",title:"TED №30945-2017",url:row.market_source_url,
          evidence:{not_customer_count:true,publication_date:"2017-01-26+01:00"}}]}) : ({
        evidence_id:row.market_evidence_id,query:row.market_opportunity_id,
        summary:{evidence_kind:"public_repository_activity",observed_at:"2026-12-23T21:00:00Z",matching_public_repositories:1},
        repositories:[{external_id:row.market_evidence_id,title:row.market_source_url.slice(19),url:row.market_source_url,
          evidence:{not_customer_count:true,stars:12,forks:3,open_issues:1}}]})),
      opportunities:candidates.map(row => ({actor_id:owner.user_id,title:"Проверить причины потерь",mechanism:"12 из 40 лидов",expected_impact:"Эффект неизвестен",
        saved_hypothesis_ids:saved.has(row.market_evidence_id) ? ["canonical-hypothesis"] : [],
        action_hints:hintsFor(row)}))
    }}));
    await page.route("**/api/actions/execute", async route => {
      const body=route.request().postDataJSON();
      expect(body.action_type).toBe("growth_strategy_generate@v1");
      const expected = growthRequests === 0 ? candidates[1] : candidates[2];
      expect(body.payload.goal).toEqual({market_evidence_id:expected.market_evidence_id,market_opportunity_id:expected.market_opportunity_id,
        market_review_revision:expected.market_review_revision,constraints:[hintsFor(expected).review_key]});
      expect(route.request().headers()["x-action-id"]).toBe(route.request().headers()["x-idempotency-key"]);
      expect(route.request().headers()["x-idempotency-key"]).toBe("market-funnel-"+createHash("sha256").update(hintsFor(expected).review_key).digest("hex"));
      growthRequests++;
      saved.add(expected.market_evidence_id);
      return route.abort("connectionreset"); // worker committed; only durable readback can confirm
    });
    await openSection("Реклама");
    const market=page.getByRole("region",{name:"Наблюдения открытого рынка"});
    const snapshot = await readMarket(page, market);
    const choose = market.getByLabel("Выберите приоритетную тему исследования");
    await expect(choose.locator("option")).toHaveCount(4);
    await expect(market.getByRole("button",{name:"Сохранить гипотезу через DecisionCore"})).toHaveCount(0);
    await chooseExact(choose, owner.user_id, marketHints(snapshot, {market_opportunity_id:candidates[1].market_opportunity_id,market_review_revision:candidates[1].market_review_revision,market_evidence_id:candidates[1].market_evidence_id}, owner));
    await expect(market.getByText("Выбранный источник: https://github.com/example/appointments")).toBeVisible();
    await market.getByRole("button",{name:"Сохранить гипотезу через DecisionCore"}).click();
    await expect(market.getByRole("status")).toContainText("Гипотеза сохранена");
    expect(growthRequests).toBe(1);
    await chooseExact(choose, owner.user_id, hintsFor(candidates[2]));
    await expect(market.getByText("Выбранный источник: https://ted.europa.eu/en/notice/30945-2017/html")).toBeVisible();
    await expect(market.getByText(/TED · опубликованных извещений/)).toBeVisible();
    await market.getByRole("button",{name:"Сохранить гипотезу через DecisionCore"}).click();
    await expect(market.getByRole("status")).toContainText("Гипотеза сохранена");
    expect(growthRequests).toBe(2);
    await openSection("ИИ");
  }
  await card.getByRole("button", {name: "В архив исследования", exact: true}).click();
  await card.getByRole("button", {name: "Подтвердить решение"}).click();
  await expect(card.getByText("В архиве · не подтверждена коммерчески")).toBeVisible();
  await expect(card.getByText("Подтверждённое решение: В архив исследования")).toBeVisible();
  await expect(card.getByRole("button", {name: "В архив исследования", exact: true})).toHaveCount(0);
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") expect(reviewAttempts).toBe(2);
  await input.fill("empty public project");
  await expect(card.getByText("Подтверждённое наблюдение · GitHub")).toHaveCount(0);
  await expect(card.getByText("Сохранённые темы для проверки")).toBeVisible();
  await expect(button).toBeDisabled();
  await confirm.check();
  await button.focus(); await button.press("Enter");
  await expect(card.getByText(/Источник подтвердил пустую выборку/)).toBeVisible();
  await input.fill("unavailable public project");
  await confirm.check();
  if (info.project.name.startsWith("Mobile ")) await button.tap();
  else await button.click();
  await expect(card.getByRole("alert")).toContainText("Источник не подтвердил наблюдение");
  await expect(card.getByText("Подтверждённое наблюдение · GitHub")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
  if (process.env.BAIOS_MARKET_BACKEND_FIXTURE !== "1") expect(requests).toBe(4);
  await page.reload();
  if (await routeButton.isVisible().catch(() => false)) await routeButton.click();
  await expect(card.getByText("Подтверждённое решение: В архив исследования")).toBeVisible();
  await expect(card.getByText("В архиве · не подтверждена коммерчески")).toBeVisible();
});
