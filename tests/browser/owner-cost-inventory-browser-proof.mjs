import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
const base=origin.origin+"/business-workspace/commercial/orders/"+config.order_id+"/attribution",headers={"X-API-Key":config.owner.key};
try{
 for(const [name,width,height,mobile] of [["desktop",1440,900,false],["mobile",390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:"America/New_York"});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  try{
   await page.goto(origin.origin);const panel=page.getByRole("region",{name:"Заказы и платежи"});const order=panel.getByRole("button",{name:/400,00 RUB/});
   const cost=panel.getByRole("region",{name:"Расходы по заказу и оценка маржи"});const recovery=panel.getByRole("region",{name:"Восстановление подтверждения расходов"});
   const category=label=>cost.getByRole("group",{name:label,exact:true});const acquisition=category("Привлечение клиента");const catalog=acquisition.getByLabel("Каталог расходов: Привлечение клиента");
   const read=async(query="")=>{const r=await page.request.get(base+query,{headers});assert.equal(r.status(),200);const payload=(await r.json()).payload;assert.equal(payload.financial_evidence.profit_minor,null);return payload.owner_cost_statement;};
   const counts=async()=>await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());
   await order.click();await panel.getByRole("button",{name:"Проверить атрибуцию",exact:true}).click();await cost.waitFor();
   const before=await read();assert.equal(before.available_expenses.length,100);assert.ok(!before.available_expenses.some(e=>e.expense_id===config.existing_expense_id));
   if(!mobile){assert.equal(before.statement_id,null);await acquisition.getByLabel("Состояние затрат").selectOption("evidence");}
   await catalog.getByRole("button",{name:"Показать все расходы"}).click();await catalog.getByText(/Страница 1 из 2/).waitFor();
   if(!mobile){await page.request.post(origin.origin+"/__fixture__/void-inventory/a-inventory-001");await catalog.getByRole("button",{name:"Далее"}).click();await cost.getByText("Список расходов изменился. Возвращаемся к первой странице.").waitFor();await catalog.getByText("Страница 1 из 2; всего 104.").waitFor();}
   await catalog.getByRole("button",{name:"Далее"}).click();await catalog.getByText("Страница 2 из 2; всего 104.").waitFor();
   const selected=mobile?"z-tail-extra":config.existing_expense_id;
   await acquisition.getByLabel("Запись расхода").selectOption(selected);
   // Page navigation must retain the exact approved selection, including its evidence row.
   await catalog.getByRole("button",{name:"Назад"}).click();await catalog.getByText(/Страница 1 из 2/).waitFor();assert.equal(await acquisition.getByLabel("Запись расхода").inputValue(),selected);
   if(!mobile)for(const label of ["Исполнение заказа","Комиссия оплаты","Налоги по заказу","Распределённые общие расходы","Другие расходы"])await category(label).getByLabel("Состояние затрат").selectOption("zero");
   const preCount=await counts();const writes=[];let lostRead=false;let committed;
   await page.route(/\/attribution(?:\?.*)?$/,async route=>{if(lostRead){lostRead=false;await route.abort();}else await route.continue();});
   await page.route("**/actions/execute",async route=>{
     const r=route.request(),h=await r.allHeaders();writes.push({body:r.postDataJSON(),action:h["x-action-id"],idem:h["x-idempotency-key"]});
     if(writes.length===2&&!mobile){const actual=await route.fetch();committed=await actual.json();assert.equal(actual.status(),200);assert.equal(committed.status,"verified",committed.reason);}
     lostRead=true;await route.abort();
   });
   await cost.getByRole("button",{name:"Подготовить подтверждение расходов",exact:true}).click();assert.equal(writes.length,0);
   await cost.getByRole("button",{name:"Подтвердить расходы по заказу",exact:true}).click();
   const reconcile=recovery.getByRole("button",{name:"Сверить сохранение расходов",exact:true});const retry=recovery.getByRole("button",{name:"Повторить подтверждение прежнего запроса",exact:true});
   await recovery.waitFor();await expect(reconcile).toBeEnabled({timeout:45000});await expect(retry).toBeHidden({timeout:45000});assert.equal(writes.length,1);
   if(mobile){
     assert.equal((await page.request.post(origin.origin+"/__fixture__/void-inventory/z-tail-extra")).status(),200);
     const current=await read("?expense_ids=z-tail-extra");assert.deepEqual(current.expense_selection,[]);
     await reconcile.click();await expect(recovery.getByRole("button",{name:"Закрыть прежний запрос",exact:true})).toBeEnabled({timeout:45000});await expect(retry).toBeHidden({timeout:45000});
     await recovery.getByRole("button",{name:"Закрыть прежний запрос",exact:true}).click();await expect(recovery).toBeHidden({timeout:45000});assert.equal(writes.length,1);
     const after=await read();assert.equal(after.statement_id,before.statement_id);assert.equal(after.owner_attested_contribution_minor,39000);
     assert.deepEqual(await counts(),{calls:["checkout","lookup"],expenses:preCount.expenses-1});
   }else{
     const exact=await read("?expense_ids="+encodeURIComponent(selected));assert.equal(exact.expense_selection[0].expense_id,selected);
     await reconcile.click();await expect(retry).toBeEnabled({timeout:45000});await retry.click();await expect(reconcile).toBeEnabled({timeout:45000});await expect(retry).toBeHidden({timeout:45000});
     assert.equal(writes.length,2);assert.deepEqual(writes[1],writes[0]);assert.equal(writes[0].action,writes[0].idem);
     await reconcile.click();await panel.getByText("Расходы сохранены и подтверждены сервером.",{exact:true}).waitFor();
     const after=await read();assert.equal(after.statement_id,committed.details.cost_statement_id);assert.equal(after.owner_cost_minor,1000);assert.equal(after.owner_attested_contribution_minor,39000);
     assert.deepEqual(await counts(),preCount);
   }
   assert.equal((await page.request.get(base+"?expense_ids="+encodeURIComponent(selected),{headers:{"X-API-Key":config.other.key}})).status(),404);
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1));
   console.log("OWNER_COST_INVENTORY_BROWSER_OK",name,"filtered_pagination revision_reset preserved_tail exact_readback safe_retry_or_void_conflict no_duplicate_expense no_external_write");
  }finally{await context.close();}
 }
}finally{await browser.close()}
