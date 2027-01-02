import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const [index,width,height,mobile] of [[0,1440,900,false],[1,390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(15000);
  const partnerId=config.partner_ids[index];let failure=mobile?"503":"drop",hold=null,requests=[],responses=[],ranks=0;
  await page.route("**/*",async route=>{
   const request=route.request(),url=new URL(request.url());
   if(url.origin!==origin.origin)return route.abort();
   if(request.method()==="POST"){
    assert.ok(url.pathname.startsWith("/business-workspace/commercial/partner-opportunities/"));
    if(url.pathname.endsWith("/rank")){ranks++;const response=await route.fetch();assert.equal(response.status(),200);return route.fulfill({response});}
    assert.ok(url.pathname.endsWith("/prepare"));
    requests.push(request.postDataJSON());
    const response=await route.fetch();responses.push(response.status());
    if(hold){const pending=hold;hold=null;pending.arrived();await pending.release;try{return await route.fulfill({response});}finally{pending.delivered();}}
    if(failure){assert.equal(response.status(),200);const mode=failure;failure=null;return mode==="drop"?route.abort():route.fulfill({status:503,json:{detail:"temporary_read_unavailable"}});}
    return route.fulfill({response});
   }
   return route.continue();
  });
  const counts=()=>page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());
  const before=await counts();
  await page.goto(origin.origin);
  const panel=page.getByRole("region",{name:"Оценка партнёрских возможностей"});
  await panel.getByLabel("Темы аудитории").fill("services");
  await panel.getByLabel("ID зарегистрированного партнёра").fill(partnerId);
  await panel.getByLabel("Название организации").fill("Synthetic partner "+width);
  await panel.getByLabel("Темы партнёра").fill("services");
  await panel.getByLabel("Число подписчиков").fill("8000");
  await panel.getByLabel("Публичный источник").fill("https://example.test/public");
  await panel.getByLabel("Публичная деловая страница контактов").fill("https://example.test/contact");
  await panel.getByRole("button",{name:"Оценить список"}).click();
  await panel.getByRole("button",{name:"Подготовить черновик"}).click();
  const business=panel.getByLabel("Название вашего бизнеса");
  const offer=panel.getByLabel("Предложение",{exact:true});
  const topic=panel.getByLabel("Тема совместного материала");
  const target=panel.getByLabel("Публичная ссылка предложения");
  await business.fill("Synthetic owner "+width);await offer.fill("Synthetic service");await topic.fill("Service collaboration");await target.fill("https://example.test/offering");
  await panel.getByRole("button",{name:"Сформировать черновик для ручного согласования"}).click();
  await expect(panel.getByRole("alert")).toBeVisible();
  assert.equal(requests.length,1);assert.equal(ranks,1);
  if(process.env.PROOF_BASELINE==="1"){
   await expect(business).toHaveCount(0);
   console.log("PARTNER_PROPOSAL_BASELINE_LOST_INPUT",width);
   await context.close();continue;
  }
  await expect(business).toHaveValue("Synthetic owner "+width);
  await expect(offer).toHaveValue("Synthetic service");await expect(topic).toHaveValue("Service collaboration");await expect(target).toHaveValue("https://example.test/offering");
  await expect(panel.getByText("Черновик согласования",{exact:true})).toBeHidden();
  await panel.getByRole("button",{name:"Повторно проверить черновик без отправки"}).click();
  await expect(panel.getByText("Черновик согласования",{exact:true})).toBeVisible();
  await expect(panel.getByText(/Сообщение не отправлено. Публикация не выполнена/)).toBeVisible();
  assert.equal(requests.length,2);assert.deepEqual(requests[0],requests[1]);assert.equal(ranks,1);
  assert.deepEqual(await counts(),before);
  // An old transport response must not cross a business change.
  let arrived,release,delivered;const arrival=new Promise(r=>arrived=r),released=new Promise(r=>release=r),delivery=new Promise(r=>delivered=r);
  hold={arrived,release:released,delivered};
  await topic.fill("Other collaboration");
  await panel.getByRole("button",{name:"Сформировать черновик для ручного согласования"}).click();await arrival;
  await page.getByRole("button",{name:"Сменить область до обновления сессии"}).click();release();await delivery;await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  await expect(panel.getByLabel("Темы аудитории")).toHaveValue("");
  await expect(panel.getByText("Черновик согласования",{exact:true})).toBeHidden();
  await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
  await expect(panel.getByLabel("Темы аудитории")).toHaveValue("");
  await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
  // Fresh rank after returning, then an archived canonical partner produces a definitive rejection.
  await panel.getByLabel("Темы аудитории").fill("services");
  await panel.getByLabel("ID зарегистрированного партнёра").fill(partnerId);
  await panel.getByLabel("Название организации").fill("Synthetic partner "+width);
  await panel.getByLabel("Темы партнёра").fill("services");
  await panel.getByLabel("Публичный источник").fill("https://example.test/public");
  await panel.getByLabel("Публичная деловая страница контактов").fill("https://example.test/contact");
  await panel.getByRole("button",{name:"Оценить список"}).click();await panel.getByRole("button",{name:"Подготовить черновик"}).click();
  await business.fill("Synthetic owner "+width);await offer.fill("Synthetic service");await topic.fill("Service collaboration");await target.fill("https://example.test/offering");
  assert.deepEqual(await counts(),before);
  assert.equal((await page.request.post(origin.origin+"/__fixture__/archive",{data:{partner_id:partnerId}})).status(),200);
  const archived=await counts();
  await panel.getByRole("button",{name:"Сформировать черновик для ручного согласования"}).click();
  await expect(panel.getByRole("alert")).toContainText("Повторно оцените список");
  await expect(business).toHaveCount(0);
  await expect(panel.getByRole("button",{name:"Повторно проверить черновик без отправки"})).toHaveCount(0);
  assert.equal(requests.length,4);assert.deepEqual(responses,[200,200,200,404]);assert.equal(ranks,2);assert.deepEqual(await counts(),archived);
  console.log("PARTNER_PROPOSAL_RECOVERY_OK",width,"exact retry/no writes/scope fence/archived partner refused");
  await context.close();
 }
}finally{await browser.close();}
