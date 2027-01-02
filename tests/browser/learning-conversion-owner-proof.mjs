import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try {
 const width=Number(process.env.PROOF_WIDTH||1440),page=await browser.newPage({viewport:{width,height:900}});page.setDefaultTimeout(20000);
 await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
 const writes=[];page.on("request",r=>{if(r.method()!=="GET")writes.push(r.method());});
 const headers={"X-API-Key":config.owner.key},base=origin.origin+"/business-workspace/learning-review";
 const read=async(name,expected="",key=headers)=>{const q=new URLSearchParams({policy_id:"growth@v1",subject_id:"lead",experiment_id:"exp-fixture-"+name,metric_key:"conversion_rate"});if(expected)q.set("expected_evidence",expected);const r=await page.request.get(base+"?"+q,{headers:key});assert.equal(r.status(),200);return r.json();};
 const positive=await read("positive"),zero=await read("zero"),hold=await read("hold"),draft=await read("draft"),stale=await read("zero","0".repeat(64));
 assert.deepEqual([positive.control_conversions,positive.control_exposures,positive.treatment_conversions,positive.treatment_exposures],[200,2000,600,2000]);
 assert.deepEqual([zero.control_conversions,zero.control_exposures,zero.treatment_conversions,zero.treatment_exposures],[0,2000,300,2000]);assert.equal(zero.uplift,.15);
 assert.equal(hold.control_conversions,hold.treatment_conversions);
 for(const row of [draft,stale,await read("positive","",{"X-API-Key":config.other.key})]){assert.equal(row.control_conversions,undefined);assert.equal(row.treatment_conversions,undefined);assert.equal(row.promotion_authorized,false);}
 const counts=async()=>await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());const before=await counts();
 await page.goto(origin.origin);const open=page.getByText("Открыть обучение на результатах экспериментов",{exact:true});await open.click();
 const panel=page.getByRole("region",{name:"Обучение на результатах экспериментов"});const experiment=panel.getByRole("combobox").nth(0),metric=panel.getByRole("combobox").nth(1),submit=panel.getByRole("button",{name:"Проверить эксперимент",exact:true});
 const choose=async name=>{await experiment.selectOption("exp-fixture-"+name);await metric.selectOption("conversion_rate");await submit.click();};
 await choose("positive");await expect(panel.getByText("200 из 2000 (10%)",{exact:true})).toBeVisible();await expect(panel.getByText("600 из 2000 (30%)",{exact:true})).toBeVisible();await expect(panel.getByText("20 п.п.",{exact:true})).toBeVisible();await expect(panel.getByText("200%",{exact:true})).toBeVisible();
 await choose("zero");await expect(panel.getByText("0 из 2000 (0%)",{exact:true})).toBeVisible();await expect(panel.getByText("300 из 2000 (15%)",{exact:true})).toBeVisible();await expect(panel.getByText("15 п.п.",{exact:true})).toBeVisible();await expect(panel.getByText(/Относительное изменение не определено/)).toBeVisible();await expect(panel.getByText(/не подтверждённые PSP продажи/)).toBeVisible();
 await panel.getByRole("button",{name:"Повторно проверить доказательство"}).click();await expect(panel.getByText("300 из 2000 (15%)",{exact:true})).toBeVisible();
 await choose("hold");await expect(panel.getByText("0 п.п.",{exact:true})).toBeVisible();await choose("draft");await expect(panel.getByText("Недостаточно доказательств",{exact:true})).toBeVisible();await expect(panel.getByText("Конверсии контрольной группы",{exact:true})).toBeHidden();
 await choose("zero");await expect(panel.getByText("300 из 2000 (15%)",{exact:true})).toBeVisible();await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();await open.click();await expect(panel.getByRole("combobox").nth(0).locator("option")).toHaveCount(1);await expect(panel.getByText("300 из 2000 (15%)",{exact:true})).toBeHidden();
 assert.deepEqual(await counts(),before);assert.deepEqual(writes,[]);
 console.log("LEARNING_CONVERSION_OWNER_OK",width,"positive counts and relative rate, zero control absolute only, hold/draft/stale/foreign honest, recheck, no writes");
}finally{await browser.close();}
