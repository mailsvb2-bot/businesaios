import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const scopes=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const width of [1440,390]){
  const page=await browser.newPage({viewport:{width,height:900}});page.setDefaultTimeout(30000);
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  await page.goto(origin.origin);const panel=page.getByRole("region",{name:"Подготовить изображения и видео для рекламы"});
  const fill=async name=>{
   await panel.getByLabel("Идентификатор кампании").fill("campaign-"+name);
   await panel.getByLabel("Заголовок",{exact:true}).fill("Service "+name);
   await panel.getByLabel("Описание услуги").fill("Description "+name);
   await panel.getByLabel("Стиль и бренд").fill("Brand "+name);
   await panel.getByLabel("Цель кампании").fill("Appointments");
  };
  const button=panel.getByRole("button",{name:"Подготовить рекламные варианты"});
  const variants=panel.getByRole("heading",{name:"Варианты для согласования"});
  let ready,release;const calls=[];
  await page.route("**/advertising/creatives/prepare",async route=>{
   const body=route.request().postDataJSON();const result=await route.fetch();assert.equal(result.status(),200);
   const payload=await result.json();const expected=route.request().headers()["x-api-key"]===scopes.owner.key?scopes.owner:scopes.foreign;
   assert.equal(payload.tenant_id,expected.tenant_id);assert.equal(payload.business_id,expected.business_id);
   assert.equal(payload.generation_submitted,false);assert.equal(payload.campaign_launched,false);assert.equal(payload.spend_authorized,false);
   assert.equal(body.use_ai,false);assert.ok(payload.creatives.length===3&&payload.creatives.every(row=>row.campaign_id===body.campaign_id&&row.kind===body.kind));
   calls.push({body,payload});
   if(ready){let marked=ready;ready=null;marked();await new Promise(r=>release=r);}
   return route.fulfill({response:result});
  });
  const held=()=>new Promise(r=>ready=r);
  await fill("old");const first=held();await button.click();await first;
  await fill("new");await panel.getByLabel("Формат креатива").selectOption("video");release();
  await button.waitFor();assert.equal(await variants.count(),0,"obsolete prepared draft must never be shown against an edited brief");
  await button.click();await variants.waitFor();assert.equal(await panel.getByText(/· Видео$/).count(),3);
  assert.equal(await panel.getByText(/Код варианта:/).count(),3);
  assert.equal(calls.length,2);
  for(const row of calls[1].payload.creatives)assert.equal(await panel.getByText(new RegExp(row.creative_id)).count(),1);
  // A separate business starts with an empty form even if its predecessor's preview was delayed.
  await fill("owner-late");const third=held();await button.click();await third;
  await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
  assert.equal(await panel.getByLabel("Идентификатор кампании").inputValue(),"");release();
  await fill("foreign");await button.click();await variants.waitFor();
  assert.equal(calls.length,4);for(const row of calls[3].payload.creatives)assert.equal(await panel.getByText(new RegExp(row.creative_id)).count(),1);
  assert.equal(await panel.getByText(new RegExp(calls[2].payload.creatives[0].creative_id)).count(),0);
  // The actual signed owner library must be scoped, and an unavailable
  // refresh must not leave the old confirmed read projection actionable.
  await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
  const libraryButton=panel.getByRole("button",{name:"Показать библиотеку"});
  const image=panel.getByText("Approved synthetic image",{exact:false});
  let libraryCalls=0,mode="valid",libraryStarted,libraryRelease;
  await page.route("**/advertising/creatives/library",async route=>{
   libraryCalls++;const real=await route.fetch();assert.equal(real.status(),200);
   const payload=await real.json(),expected=route.request().headers()["x-api-key"]===scopes.owner.key?scopes.owner:scopes.foreign;
   assert.equal(payload.tenant_id,expected.tenant_id);assert.equal(payload.business_id,expected.business_id);
   if(expected===scopes.owner)assert.ok(payload.owned_images.some(row=>row.receipt_id===scopes.owner.receipt_id));
   else assert.equal(payload.owned_images.length,0);
   if(mode==="late"){libraryStarted();await new Promise(r=>libraryRelease=r);}
   if(mode==="unavailable")return route.fulfill({status:503,body:"unavailable"});
   if(mode==="wrong-scope")return route.fulfill({response:real,json:{...payload,business_id:"synthetic-wrong-business"}});
   return route.fulfill({response:real});
  });
  await libraryButton.click();await image.waitFor();
  const downloaded=page.waitForEvent("download");
  await panel.getByRole("button",{name:"Скачать файл"}).click();
  const file=await downloaded;assert.equal(file.suggestedFilename(),"creative-"+scopes.owner.receipt_id+".png");
  mode="unavailable";await libraryButton.click();await panel.getByRole("alert").waitFor();
  assert.equal(await image.count(),0,"unconfirmed refresh must remove the stale library");
  mode="wrong-scope";await libraryButton.click();await panel.getByRole("alert").waitFor();
  assert.equal(await image.count(),0,"unrelated response must not be admitted");
  mode="valid";await libraryButton.click();await image.waitFor();assert.equal(libraryCalls,4);
  mode="late";const started=new Promise(r=>libraryStarted=r);await libraryButton.click();await started;
  await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();
  mode="valid";libraryRelease();
  await libraryButton.click();await panel.getByText("Изображения для скачивания: 0.",{exact:false}).waitFor();
  assert.equal(await image.count(),0);assert.equal(libraryCalls,6);

  console.log("ADVERTISING_LIBRARY_SIGNED_BROWSER_OK",width,"one synthetic download, unavailable and wrong-scope rejected");
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1));
  console.log("ADVERTISING_BRIEF_REVISION_SIGNED_BROWSER_OK",width,"requests",calls.length,"no generation, publication, spend");
  await page.close();
 }
}finally{await browser.close();}
