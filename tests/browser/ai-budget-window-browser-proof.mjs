import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");
assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;
assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,
  args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try {
  const view=async(key)=>{
    const response=await fetch(origin.origin+"/business-workspace/ai-budget",{headers:{"X-API-Key":key}});
    assert.equal(response.status,200);
    return response.json();
  };
  const expected=(foreign=false)=>config.expected.map(p=>({period:p.period,
    reserved:foreign?0:p.reserved_tokens, remaining:p.tenant_cap-(foreign?0:p.reserved_tokens)}));
  for(const scope of [config.owner,config.other]){
    const foreign=scope===config.other, data=await view(scope.key);
    assert.equal(data.tenant_id,scope.tenant_id);
    assert.equal(data.available,true);
    assert.equal(data.reserved_tokens,0);
    assert.deepEqual(data.periods.map(p=>({period:p.period,reserved:p.reserved_tokens,remaining:p.remaining_tokens})),expected(foreign));
  }
  const counts=()=>fetch(origin.origin+"/__fixture__/counts").then(r=>r.json());
  const before=await counts();
  const names={day:"Сегодня",week:"Неделя",month:"Месяц"};
  const fmt=n=>n.toLocaleString("ru-RU");
  for(const width of [1440,390]){
    const page=await browser.newPage({viewport:{width,height:900},isMobile:width===390,hasTouch:width===390});
    page.setDefaultTimeout(20000);
    await page.route("**/*",route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
    const writes=[];
    page.on("request",r=>{if(r.method()!=="GET")writes.push(r.method());});
    await page.goto(origin.origin);
    const open=()=>page.getByText("Открыть расходы и лимиты ИИ",{exact:true}).click();
    const panel=page.getByRole("region",{name:"Расходы и лимиты ИИ"});
    const check=async(foreign)=>{
      for(const row of expected(foreign)){
        const line=panel.getByRole("row").filter({has:page.getByRole("cell",{name:names[row.period],exact:true})});
        await expect(line.getByRole("cell").nth(2)).toHaveText(fmt(row.reserved));
        await expect(line.getByRole("cell").nth(5)).toContainText(fmt(row.remaining));
      }
    };
    await open();await check(false);
    await panel.getByRole("button",{name:"Обновить"}).click();await check(false);
    await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();await open();await check(true);
    await page.getByRole("button",{name:"Сменить тестовый бизнес"}).click();await open();await check(false);
    assert.deepEqual(writes,[]);
    await page.close();
    console.log("AI_BUDGET_SIGNED_BROWSER_OK width="+width);
  }
  assert.deepEqual(await counts(),before);
}finally{await browser.close();}
