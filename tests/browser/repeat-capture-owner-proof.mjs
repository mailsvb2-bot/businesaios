import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const { chromium }=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try{
 for(const [width,mobile] of [[1440,false],[390,true]]){
  const context=await browser.newContext({viewport:{width,height:900},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(30000);
  const writes=[];page.on("request",r=>{if(r.method()!=="GET")writes.push(r.url())});
  await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  await page.goto(origin.origin+"/__fixture__/repeat");
  const panel=page.getByRole("region",{name:"Заказы и платежи"});const diagnosis=panel.getByRole("region",{name:"Диагностика переходов зрелых обращений"});
  const read=async()=>{const response=page.waitForResponse(r=>r.url().endsWith("/commercial/funnel-metrics"));await panel.getByRole("button",{name:"Проверить показатели"}).click();const actual=await response;assert.equal(actual.status(),200);return await actual.json();};
  const data=await read();const stage=data.mature_funnel_loss.stages[6];assert.deepEqual([stage.previous_stage_count,stage.current_stage_count,stage.unknown_count,stage.observed_loss_rate],[2,1,1,null]);
  const repeat=diagnosis.getByText("Оплата → повторная продажа: 1 из 2",{exact:true});await repeat.click();
  const details=repeat.locator("..");
  await details.getByText("Часть результатов недоступна: 1; доля не рассчитана.",{exact:true}).waitFor();
  await details.getByText("Не хватает доказательств оплаты — требует проверки владельца.",{exact:true}).waitFor();
  assert.match(await diagnosis.innerText(),/это не метрика удержания всех клиентов/);
  await page.getByRole("button",{name:"Другой бизнес",exact:true}).click();
  const foreign=await read();assert.equal(foreign.business_id,"foreign");assert.equal(foreign.mature_funnel_loss.stages[6].previous_stage_count,0);
  await diagnosis.getByText("Оплата → повторная продажа: 0 из 0",{exact:true}).waitFor();
  assert.equal(writes.length,0);assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth+1));
  console.log("REPEAT_CAPTURE_SIGNED_BROWSER_OK",mobile?"mobile":"desktop","exact_scope historical_receipts_unknown_zero_writes");
  await context.close();
 }
}finally{await browser.close()}
