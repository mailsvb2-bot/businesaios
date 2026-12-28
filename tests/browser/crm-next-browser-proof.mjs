import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { pathToFileURL } from "node:url";
import { randomUUID } from "node:crypto";
import path from "node:path";

const { chromium } = await import(pathToFileURL(process.env.PW_MODULE));
const url = new URL(process.env.PROOF_UI);
assert.equal(url.protocol, "http:");
assert.ok(["127.0.0.1", "localhost"].includes(url.hostname));
const runtimeRoot = path.resolve(process.env.PROOF_RUNTIME);
assert.match(path.basename(runtimeRoot), /^businessaios-browser-e2e-/);
const repo = path.resolve(process.env.PROOF_REPO);
const python = process.env.PROOF_PYTHON || "python";
const browser = await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,args:["--no-sandbox","--disable-dev-shm-usage"]});
const local = "2030-01-20T10:00";
const expected = Date.parse("2030-01-20T09:00:00Z");
try {
  for (const [name,channel,width,height,mobile] of [["desktop","telegram",1280,900,false],["mobile","line",390,844,true]]) {
    const context = await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:"America/New_York"});
    const page = await context.newPage();
    page.setDefaultTimeout(45000); // HTTP harness outlives the canonical 30s worker deadline; no product timeout change.
    // Browser never touches a network destination other than this disposable local UI.
    const writes = [];
    let loseAcknowledgement = false;
    await page.route("**/*",route => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    // Inject only transport acknowledgement loss *after* the actual signed
    // backend processes the one explicit command; canonical GET readback is untouched.
    await page.route("**/api/actions/execute", async route => {
      if (new URL(route.request().url()).origin !== url.origin) return route.abort();
      if (!loseAcknowledgement) return route.continue();
      loseAcknowledgement = false;
      const actual = await route.fetch({timeout:45000});
      assert.equal(actual.status(),200);
      const body = await actual.json();
      assert.ok(["verified","unverified"].includes(body.status));
      await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({status:"unverified",reason:"runtime_tenant_worker_outcome_unknown"})});
    });
    page.on("request", req => {
      if(req.method()==="POST" && req.url().endsWith("/api/actions/execute")) writes.push(req.postDataJSON());
    });
    try {
      await page.goto(url.origin+"/");
      assert.equal(await page.evaluate(()=>Intl.DateTimeFormat().resolvedOptions().timeZone),"America/New_York");
      const slug=randomUUID().slice(0,8);
      await page.getByLabel("Название бизнеса").fill("CRM next action "+name);
      await page.getByLabel("Email владельца").fill("crm-"+slug+"@example.test");
      await page.getByLabel("Сфера").fill("services");
      await page.getByLabel("Город").fill("Test");
      await page.getByRole("button",{name:/Продолжить/}).click();
      await page.getByRole("button",{name:/Больше клиентов/}).click();
      await page.getByRole("button",{name:/Продолжить/}).click();
      await page.getByRole("button",{name:/Продолжить/}).click();
      await page.getByRole("button",{name:/Советник/}).click();
      const registration=page.waitForResponse(r=>r.url().includes("/api/public-site/cta/start")&&r.request().method()==="POST");
      await page.getByRole("button",{name:/Создать мой ClientPlatform/}).click();
      const created=await registration; assert.equal(created.status(),200);
      const owner=await created.json();
      const headers={"X-API-Key":owner.owner_session.api_key};
      const base=url.origin+"/api/business-workspace/commercial";
      assert.equal((await page.request.get(base+"/leads",{headers})).status(),403,"provisional CTA must not be a canonical owner");
      const seed=execFileSync(python,["-m","tests.browser.seed_verified_cta_owner",runtimeRoot,owner.intake_id,owner.tenant_id,owner.business_id,owner.user_id,"crm-next",channel],
        {cwd:repo,env:{...process.env,PYTHONPATH:repo},encoding:"utf8",timeout:60000});
      const leadId=seed.match(/CRM_NEXT_SEED_OK\s+(\S+)/)?.[1];assert.ok(leadId,"canonical synthetic seed must return lead id");
      const getLead=async()=>{
        const result=await page.request.get(base+"/leads",{headers}); assert.equal(result.status(),200);
        const data=await result.json(); assert.equal(data.work.business_timezone,"Europe/Berlin");
        assert.ok(data.work.ops.includes("crm_next"));
        const row=data.leads.find(x=>x.lead_id===leadId);
        assert.ok(row);assert.equal(row.channel,channel);return row;
      };
      const initial=await getLead();
      assert.equal(initial.sales_stage,"qualified");assert.equal(initial.next_contact_at_ms,null);
      const contextRead=await page.request.get(base+"/leads/"+encodeURIComponent(leadId)+"/context",{headers});
      assert.equal(contextRead.status(),200);
      assert.equal((await contextRead.json()).inbound_message_count,1);
      const finance=page.getByRole("link",{name:"Финансы",exact:true});
      if(await finance.isVisible())await finance.click();
      const panel=page.getByRole("region",{name:"Заказы и платежи"});
      await panel.waitFor({state:"visible"});
      const refreshed=page.waitForResponse(r=>r.url().endsWith("/commercial/leads")&&r.request().method()==="GET");
      await panel.getByRole("button",{name:"Обновить",exact:true}).click();
      assert.equal((await refreshed).status(),200);
      const open=async(stage)=>{
        const btn=panel.getByRole("button",{name:new RegExp(channel+" · "+stage)});
        await btn.click();
        const work=panel.getByLabel("Работа с лидом");
        await work.waitFor({state:"visible"});return work;
      };
      const submit=async(work,button,op,unknown=false)=>{
        const response=page.waitForResponse(r=>r.url().endsWith("/api/actions/execute")&&r.request().method()==="POST"&&r.request().postDataJSON().payload.op===op);
        const reload=page.waitForResponse(r=>r.url().endsWith("/commercial/leads")&&r.request().method()==="GET").catch(error=>({error}));
        await work.getByRole("button",{name:button,exact:true}).click();
        const actual=await response;assert.equal(actual.status(),200);
        const payload=await actual.json();
        if(unknown){
          assert.equal(payload.status,"unverified");
          await panel.getByText(/Результат команды не подтверждён.*повторно команду не отправляли/).waitFor({state:"visible"});
          const readback=await reload; if(readback.error)throw readback.error;
          assert.equal(readback.status(),200);
          return {unknown:true};
        }
        if(payload.status!=="verified")throw Error("actual signed command not verified: "+String(payload.reason||payload.status));
        assert.equal(payload.details.lead.lead_id,leadId);
        const request=actual.request().postDataJSON();
        assert.equal(request.action_type,"sales_pipeline@v1");
        assert.equal(request.payload.business_id,owner.business_id);
        assert.equal(actual.request().headers()["x-api-key"],owner.owner_session.api_key);
        const readback=await reload; if(readback.error)throw readback.error;
        assert.equal(readback.status(),200);
        await work.waitFor({state:"hidden"});
        return {arg:JSON.parse(request.payload.arg),receipt:payload.details.lead};
      };
      let work=await open("qualified");
      await work.getByLabel(/Следующий контакт \(Europe\/Berlin\)/).fill(local);
      await work.getByLabel("Что сделать").selectOption("prepare_offer");
      const planned=await submit(work,"Запланировать","crm_next");
      assert.deepEqual(planned.arg,{lead_id:leadId,local_start:local,timezone:"Europe/Berlin",next_contact_action:"prepare_offer",expected_updated_at_ms:initial.updated_at_ms});
      assert.equal(planned.receipt.next_contact_at_ms,expected);
      assert.equal(planned.receipt.next_contact_action,"prepare_offer");
      const persisted=await getLead();
      assert.equal(persisted.next_contact_at_ms,expected);assert.equal(persisted.updated_at_ms,planned.receipt.updated_at_ms);
      assert.equal(persisted.next_contact_action,"prepare_offer");

      const denied=async(arg)=>{
        const key=randomUUID();
        const result=await page.request.post(url.origin+"/api/actions/execute",{headers:{...headers,"X-Action-ID":key,"X-Idempotency-Key":key},
          timeout:45000,data:{action_type:"sales_pipeline@v1",payload:{tenant_id:owner.tenant_id,business_id:owner.business_id,user_id:owner.user_id,channel:"web",op:"crm_next",arg:JSON.stringify(arg)}}});
        assert.ok(result.status()!==200 || (await result.json()).status!=="verified","stale or closed command must not verify");
      };
      await denied({...planned.arg,local_start:"2030-01-21T10:00"});
      assert.equal((await getLead()).updated_at_ms,persisted.updated_at_ms);
      work=await open("qualified");
      assert.equal(await work.getByLabel(/Следующий контакт \(Europe\/Berlin\)/).inputValue(),local);
      assert.equal(await work.getByLabel("Что сделать").inputValue(),"prepare_offer");
      assert.match(await work.innerText(),/2030-01-20 10:00.*Europe\/Berlin/);
      const cleared=await submit(work,"Снять план","crm_next");
      assert.equal(cleared.arg.local_start,null);assert.equal(cleared.arg.next_contact_action,null);
      assert.equal(cleared.receipt.next_contact_at_ms,null);assert.equal(cleared.receipt.next_contact_action,null);
      assert.equal((await getLead()).next_contact_at_ms,null);
      work=await open("qualified");
      await work.getByLabel(/Следующий контакт \(Europe\/Berlin\)/).fill(local);
      await work.getByLabel("Что сделать").selectOption("prepare_offer");
      loseAcknowledgement=true;
      const commandsBefore=writes.length;
      await submit(work,"Запланировать","crm_next",true);
      const reconciled=await getLead();
      assert.equal(reconciled.next_contact_at_ms,expected);
      assert.equal(reconciled.next_contact_action,"prepare_offer");
      assert.equal(writes.length,commandsBefore+1);
      // Refresh keeps the selected lead visible; new revision gives new controls.
      await panel.getByRole("button",{name:"Обновить",exact:true}).waitFor({state:"visible"});
      await panel.getByLabel("Работа с лидом").waitFor({state:"hidden"});
      work=await open("qualified");
      await work.getByLabel(/^Этап/).selectOption("do_not_contact");
      const terminal=await submit(work,"Сменить этап","crm_stage");
      assert.equal(terminal.receipt.sales_stage,"do_not_contact");
      assert.equal(terminal.receipt.next_contact_at_ms,null);
      assert.equal(terminal.receipt.next_contact_action,null);
      const closed=await getLead();
      assert.equal(closed.sales_stage,"do_not_contact");assert.equal(closed.next_contact_at_ms,null);
      work=await open("do_not_contact");
      await work.getByText(/План следующего контакта закрыт/).waitFor({state:"visible"});
      assert.equal(await work.getByRole("button",{name:"Запланировать",exact:true}).count(),0);
      await denied({...planned.arg,expected_updated_at_ms:closed.updated_at_ms});
      const unchanged=await getLead();assert.equal(unchanged.updated_at_ms,closed.updated_at_ms);
      assert.equal(unchanged.next_contact_at_ms,null);
      const orders=await page.request.get(base+"/orders",{headers});
      assert.equal(orders.status(),200);assert.deepEqual((await orders.json()).orders,[]);
      assert.equal(writes.length,4);assert.deepEqual(writes.map(r=>r.payload.op),["crm_next","crm_next","crm_next","crm_stage"]);
      console.log("CRM_NEXT_SIGNED_BROWSER_OK",name,channel,"browser=America/New_York business=Europe/Berlin UTC="+new Date(expected).toISOString(),"verified=3 exact_lost_ack=readback_no_replay stale=blocked terminal=blocked orders=0");
    } finally { await context.close(); }
  }
} finally { await browser.close(); }
