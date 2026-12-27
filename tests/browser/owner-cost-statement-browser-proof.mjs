import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,args:["--no-sandbox","--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const [name,width,height,mobile] of [["desktop",1280,900,false],["mobile",390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:"America/New_York"});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  const writes=[];await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  page.on("request",r=>{if(r.method()==="POST"&&!r.url().includes("/__fixture__/"))writes.push(r.postDataJSON());});
  const base=origin.origin+"/business-workspace/commercial/orders/"+config.order_id+"/attribution";
  const headers={"X-API-Key":config.owner.key};
  const panel=page.getByRole("region",{name:"Заказы и платежи"});const order=panel.getByRole("button",{name:/400,00 RUB/});
  const cost=panel.getByRole("region",{name:"Расходы по заказу и оценка маржи"});
  const read=async()=>{const r=await page.request.get(base,{headers});assert.equal(r.status(),200);const payload=(await r.json()).payload;assert.equal(payload.financial_evidence.profit_minor,null);return payload.owner_cost_statement;};
  const review=async()=>{await order.waitFor({state:"visible"});if(await order.getAttribute("aria-expanded")!=="true")await order.click();await panel.getByRole("button",{name:"Проверить атрибуцию",exact:true}).click();await cost.waitFor({state:"visible"});};
  const category=label=>cost.getByRole("group",{name:label,exact:true});
  const mode=(label,value)=>category(label).getByLabel("Состояние затрат").selectOption(value);
  try{
   await page.goto(origin.origin);await review();const before=await read();
   if(name==="desktop"){
    assert.equal(before.statement_id,null);
    await mode("Привлечение клиента","evidence");await category("Привлечение клиента").getByLabel("Запись расхода").selectOption(config.existing_expense_id);
    await mode("Исполнение заказа","evidence");await category("Исполнение заказа").getByLabel("Запись расхода").selectOption("new");
    await category("Исполнение заказа").getByLabel("Идентификатор документа (без персональных данных)").fill("browser-cost-doc");
    await category("Исполнение заказа").getByLabel("Сумма RUB").fill("50");
    for(const k of ["Налоги по заказу","Распределённые общие расходы","Другие расходы"])await mode(k,"zero");
   }else{
    assert.equal(before.owner_attested_contribution_minor,null);assert.equal(before.inputs.psp_fee,null);
    await mode("Комиссия оплаты","zero");
   }
   await cost.getByRole("button",{name:"Подготовить подтверждение расходов",exact:true}).click();assert.equal(writes.length,0);
   let ack;await page.route("**/actions/execute",async route=>{const response=await route.fetch();ack=await response.json();assert.equal(response.status(),200);assert.equal(ack.status,"verified",ack.reason);await route.abort();});
   await cost.getByRole("button",{name:"Подтвердить расходы по заказу",exact:true}).click();
   await panel.getByText("Расходы сохранены и подтверждены сервером.",{exact:true}).waitFor({state:"visible"});
   await page.unroute("**/actions/execute");assert.equal(writes.length,1);assert.equal(writes[0].action_type,"business_admin@v1");assert.equal(writes[0].payload.op,"order_cost_statement");
   const after=await read();assert.equal(after.statement_id,ack.details.cost_statement_id);assert.equal(after.statement_decision_id,ack.details.decision_id);assert.equal(after.current,true);
   assert.equal(after.owner_attested_contribution_minor,name==="desktop"?null:34000);
   await expect(cost).toContainText(name==="desktop"?"Маржа по подтверждённым владельцем затратам: не установлена":"Маржа по подтверждённым владельцем затратам: 340,00 RUB");
   assert.deepEqual(await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json()),{calls:["checkout","lookup"],expenses:2});
   assert.equal((await page.request.get(base,{headers:{"X-API-Key":config.other.key}})).status(),404);
   if(mobile){assert.equal((await page.request.post(origin.origin+"/__fixture__/reverse")).status(),200);await panel.getByRole("button",{name:"Обновить",exact:true}).click();await review();
    assert.equal((await read()).owner_attested_contribution_minor,null);await expect(cost).toContainText("Маржа по подтверждённым владельцем затратам: не установлена");assert.equal(writes.length,1);}
   console.log("OWNER_COST_STATEMENT_BROWSER_OK",name,"actual signed ACK-loss local classification, independent profit remains unknown, no duplicate or external write");
  }finally{await context.close();}
 }
}finally{await browser.close();}
