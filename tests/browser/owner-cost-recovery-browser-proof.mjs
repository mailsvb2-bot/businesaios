import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try {
 const desktop=process.env.PROOF_DESKTOP==="1";
 const context=await browser.newContext({viewport:desktop?{width:1280,height:900}:{width:390,height:844},isMobile:!desktop,hasTouch:!desktop});
 const page=await context.newPage();page.setDefaultTimeout(45000);
 await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
 await page.goto(origin.origin);
 const panel=page.getByRole("region",{name:"Заказы и платежи"});
 const order=panel.getByRole("button",{name:/400,00 RUB/});
 const cost=panel.getByRole("region",{name:"Расходы по заказу и оценка маржи"});
 const recovery=panel.getByRole("region",{name:"Восстановление подтверждения расходов"});
 const attribution=panel.getByRole("button",{name:"Проверить атрибуцию",exact:true});
 const reconcile=recovery.getByRole("button",{name:"Сверить сохранение расходов",exact:true});
 const repeat=recovery.getByRole("button",{name:"Повторить подтверждение прежнего запроса",exact:true});
 const headers={"X-API-Key":config.owner.key};
 const base=origin.origin+"/business-workspace/commercial/orders/"+config.order_id+"/attribution";
 const read=async()=>{const r=await page.request.get(base,{headers});assert.equal(r.status(),200);const row=(await r.json()).payload;assert.equal(row.financial_evidence.profit_minor,null);return row.owner_cost_statement;};
 await order.click();await attribution.click();await cost.waitFor();
 const before=await read();assert.equal(before.statement_id,null);
 const category=label=>cost.getByRole("group",{name:label,exact:true});
 await category("Исполнение заказа").getByLabel("Состояние затрат").selectOption("evidence");
 await category("Исполнение заказа").getByLabel("Запись расхода").selectOption("new");
 await category("Исполнение заказа").getByLabel("Идентификатор документа (без персональных данных)").fill("recovery-test-doc");
 await category("Исполнение заказа").getByLabel("Сумма RUB").fill("50");
 await cost.getByRole("button",{name:"Подготовить подтверждение расходов",exact:true}).click();
 let lostRead=true;const writes=[];
 await page.route("**/attribution",async route=>{if(lostRead){lostRead=false;await route.abort();}else await route.continue();});
 await page.route("**/actions/execute",async route=>{
  const r=route.request();const h=await r.allHeaders();writes.push({body:r.postDataJSON(),action:h["x-action-id"],idem:h["x-idempotency-key"]});
  if(writes.length===2){const response=await fetch(r.url(),{method:"POST",headers:{"X-API-Key":config.owner.key,"X-Action-ID":h["x-action-id"],"X-Idempotency-Key":h["x-idempotency-key"],"Content-Type":"application/json"},body:r.postData()});assert.equal(response.status,200);assert.equal((await response.json()).status,"verified");lostRead=true;}
  await route.abort();
 });
 await cost.getByRole("button",{name:"Подтвердить расходы по заказу",exact:true}).click();
 await recovery.waitFor({timeout:8000});await expect(reconcile).toBeEnabled({timeout:45000});await expect(repeat).toBeHidden();
 assert.equal((await read()).statement_id,null);assert.equal(writes.length,1);
 await reconcile.click();await expect(repeat).toBeEnabled();
 // Collapse/reopen invalidates freshness, but not the approved command.
 await order.click();await order.click();await expect(repeat).toBeHidden();
 await reconcile.click();await expect(repeat).toBeEnabled();
 await repeat.click();await expect(reconcile).toBeEnabled({timeout:45000});await expect(repeat).toBeHidden();
 assert.equal(writes.length,2);assert.deepEqual(writes[1],writes[0]);assert.equal(writes[0].action,writes[0].idem);
 await reconcile.click();
 await panel.getByText("Расходы сохранены и подтверждены сервером.",{exact:true}).waitFor();
 await expect(recovery).toBeHidden();
 const after=await read();assert.equal(after.statement_decision_id,"api-command:"+config.owner.tenant_id+":"+writes[0].action);assert.equal(after.current,true);assert.equal(after.owner_attested_contribution_minor,null);
 assert.deepEqual(await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json()),{calls:["checkout","lookup"],expenses:2});
 // Another signed owner command wins the canonical CAS while the next
 // locally approved request is still in doubt. It must not be replayed.
 await category("Комиссия оплаты").getByLabel("Состояние затрат").selectOption("zero");
 await cost.getByRole("button",{name:"Подготовить подтверждение расходов",exact:true}).click();
 lostRead=true;
 await cost.getByRole("button",{name:"Подтвердить расходы по заказу",exact:true}).click();
 await recovery.waitFor();await expect(reconcile).toBeEnabled({timeout:45000});await expect(repeat).toBeHidden();
 assert.equal(writes.length,3);
 const concurrent=structuredClone(writes[2].body), req=JSON.parse(concurrent.payload.arg);
 req.costs.psp_fee=null;req.costs.tax=[];concurrent.payload.arg=JSON.stringify(req);
 const competingKey="cost-concurrent-fixture";
 const committed=await page.request.post(origin.origin+"/actions/execute",{headers:{...headers,"X-Action-ID":competingKey,"X-Idempotency-Key":competingKey},data:concurrent});
 assert.equal(committed.status(),200);assert.equal((await committed.json()).status,"verified");
 await reconcile.click();
 await expect(recovery.getByRole("button",{name:"Закрыть прежний запрос",exact:true})).toBeEnabled();await expect(repeat).toBeHidden();
 assert.equal((await read()).statement_decision_id,"api-command:"+config.owner.tenant_id+":"+competingKey);
 await recovery.getByRole("button",{name:"Закрыть прежний запрос",exact:true}).click();await expect(recovery).toBeHidden();
 assert.equal(writes.length,3);
 assert.deepEqual(await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json()),{calls:["checkout","lookup"],expenses:2});
 console.log("OWNER_COST_RECOVERY_BROWSER_OK: exact-key recovery after pre-delivery loss, post-commit lost ACK + lost read, concurrent CAS conflict, no duplicate expense");
}finally{await browser.close();}
