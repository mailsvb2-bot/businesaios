import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.hostname,"127.0.0.1");
const scope=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,headless:true,args:["--no-sandbox","--disable-dev-shm-usage"]});
try{for(const [width,name] of [[1440,"a"],[390,"b"]]){
 const fixture=scope[name],context=await browser.newContext({viewport:{width,height:900},ignoreHTTPSErrors:true}),page=await context.newPage();
 const writes=[];let lose=true,failRead=false,malform=false;
 try{
  await page.route("**/*",async route=>{
   const request=route.request(),url=new URL(request.url());if(url.origin!==origin.origin)return route.abort();
   if(request.method()==="POST"&&url.pathname.startsWith("/platform-support/cases/")){
    writes.push({path:url.pathname,body:request.postDataJSON()});const actual=await route.fetch();assert.equal(actual.status(),200);
    if(lose){lose=false;return route.abort();}if(malform){malform=false;const body=await actual.json();return route.fulfill({json:{...body,revision:body.revision+1}});}return route.fulfill({response:actual});
   }
   if(request.method()==="GET"&&url.pathname==="/platform-support/cases"&&failRead){failRead=false;return route.fulfill({status:503,json:{detail:"isolated read outage"}});}
   return route.continue();
  });
  await page.goto(origin.origin);await page.getByLabel("Ключ доступа оператора").fill(fixture.operator);await page.getByRole("button",{name:"Войти в поддержку"}).click();
  await page.getByText("Fixture case "+name,{exact:true}).waitFor();
  const row=page.locator("li").filter({hasText:"Fixture case "+name});
  const another=page.locator("li").filter({hasText:"Another case "+name});
  await row.getByRole("button",{name:"Закрыть обращение"}).click();
  await page.getByRole("alert").waitFor();
  await page.getByRole("button",{name:"Обновить очередь"}).click();
  await expect(row).toHaveCount(0);assert.equal(writes.length,1);
  const recovery=page.getByRole("region",{name:"Сверка исходного действия оператора"});
  if(process.env.PROOF_BASELINE==="1"){
   await expect(recovery).toHaveCount(0);await expect(another.getByRole("button",{name:"Взять в работу"})).toBeEnabled();
   console.log("BASELINE_OPERATOR_ORIGINAL_ACK_LOST_AFTER_QUEUE_REFRESH",width);continue;
  }
  await expect(recovery).toBeVisible();await expect(another.getByRole("button",{name:"Взять в работу"})).toBeDisabled();
  failRead=true;await recovery.getByRole("button",{name:"Повторить исходное действие"}).click();
  await page.getByText("Операция подтверждена. Общую очередь можно обновить позже.",{exact:true}).waitFor();
  assert.deepEqual(writes[1],writes[0]);await expect(recovery).toHaveCount(0);await expect(another.getByRole("button",{name:"Взять в работу"})).toBeDisabled();
  const detail=await fetch(origin.origin+"/platform-support/cases/"+fixture.case,{headers:{"X-API-Key":fixture.operator}}).then(r=>r.json());assert.equal(detail.status,"resolved");assert.equal(detail.revision,3);
  const history=await fetch(origin.origin+"/platform-support/cases/"+fixture.case+"/history",{headers:{"X-API-Key":fixture.operator}}).then(r=>r.json());assert.equal(history.total,3);
  await page.getByRole("button",{name:"Обновить очередь"}).click();await expect(another.getByRole("button",{name:"Взять в работу"})).toBeEnabled();
  malform=true;await another.getByRole("button",{name:"Взять в работу"}).click();await expect(recovery).toBeVisible();await page.getByRole("alert").waitFor();
  await recovery.getByRole("button",{name:"Повторить исходное действие"}).click();await page.getByText("Изменение подтверждено сервером. Обращение "+fixture.other+".",{exact:true}).waitFor();assert.equal(writes.length,4);assert.deepEqual(writes[2],writes[3]);assert.notEqual(writes[2].body.idempotency_key,writes[0].body.idempotency_key);
  console.log("SIGNED_SUPPORT_OPERATOR_RECOVERY_OK",width,"exact replay, 3 revisions, GET outage, blocked new operation, strict receipt of deliberate next action");
 }finally{await context.close();}
}}finally{await browser.close();}
