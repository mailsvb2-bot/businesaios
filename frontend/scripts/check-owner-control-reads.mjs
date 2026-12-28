// Real Chromium verifies the administrative read budget and owner scope.
// Only synthetic read responses are used; no provider, mutation or service.
import assert from "node:assert/strict";
import { mkdtemp, writeFile, rm } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { createServer } from "vite";
import react from "@vitejs/plugin-react";
import { chromium } from "@playwright/test";

const root = fileURLToPath(new URL("../", import.meta.url));
const dir = await mkdtemp(path.join(root, ".owner-controls-smoke-"));
let server, browser;
try {
  await writeFile(path.join(dir, "index.html"), '<!doctype html><html><body><div id="root"></div><script type="module" src="./fixture.jsx"></script></body></html>');
  await writeFile(path.join(dir, "fixture.jsx"), `import React, {useEffect,useMemo,useState} from "react";
import { createRoot } from "react-dom/client";
import { OwnerControlWorkspace } from "../src/OwnerControlWorkspace.jsx";
import { createInitialOwnerRead } from "../src/initialOwnerReads.js";
const c=window.controls={requests:[],mutations:[],holdBudget:true,holdTeam:false,foreignTeam:false,denyRecovery:false,ready:false};
const budgetUrl="/fixture/business-workspace/ai-budget";
async function getJson(url,headers){
  const key=headers["X-API-Key"], n=key==="owner-a"?"a":"b", base={tenant_id:"tenant-"+n,business_id:"business-"+n};
  c.requests.push({url,key});
  if(url===budgetUrl){
    if(c.holdBudget)await new Promise(resolve=>{c.releaseBudget=resolve});
    return {...base,periods:[{period:"day",spent_tokens:42}],reserved_tokens:0,calls_today:1};
  }
  if(url.includes("owner-inbox"))return {...base,cards:[]};
  if(url.endsWith("/team")){
    if(c.holdTeam)await new Promise(resolve=>{c.releaseTeam=resolve});
    return {...base,business_id:c.foreignTeam?"foreign":base.business_id,actor_id:"900",change_endpoint:"/actions/execute",change_actions:{role:"synthetic_role"},staff:[{user_id:n==="a"?"101":"202",effective_role:"operator",permissions:["read"],roles:["operator"]}],grantable_roles:["operator"]};
  }
  if(url.endsWith("/tariff-history"))return {...base,changes:[]};
  if(url.endsWith("/recovery")){
    if(c.denyRecovery)throw Object.assign(new Error("denied"),{httpStatus:403});
    return {...base,groups:{},unavailable_providers:[]};
  }
  if(url.endsWith("/learning-experiments"))return {...base,experiments:[{experiment_id:"x",name:"Synthetic experiment",policy_id:"p",subject_id:"s",metrics:["m"]}]};
  throw Error("unexpected request "+url);
}
function Fixture(){
  const [owner,setOwner]=useState("a"),[active,setActive]=useState(true);
  c.switchOwner=setOwner;c.setActive=setActive;
  const headers=useMemo(()=>({"X-API-Key":"owner-"+owner}),[owner]);
  const initial=useMemo(()=>createInitialOwnerRead(getJson,headers["X-API-Key"]),[headers]);
  useEffect(()=>{void initial(budgetUrl,headers);c.ready=true;},[headers,initial]);
  return <OwnerControlWorkspace baseApi="/fixture" headers={headers} tenantId={"tenant-"+owner} businessId={"business-"+owner} active={active} getJson={getJson} initialGetJson={initial} postJson={async(...args)=>{c.mutations.push(args);throw Error("mutation forbidden")}}/>;
}
createRoot(document.getElementById("root")).render(<Fixture/>);`);
  server = await createServer({ root, configFile: false, plugins: [react()], server: { host: "127.0.0.1", port: 43292, strictPort: true }, logLevel: "error" });
  await server.listen();
  browser = await chromium.launch({ executablePath: process.env.BAIOS_TEST_CHROMIUM || undefined, args: ["--no-sandbox"] });
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror",error=>errors.push(error.message));
  await page.goto(`http://127.0.0.1:43292/${path.basename(dir)}/index.html`);
  await page.waitForFunction(()=>window.controls.ready&&typeof window.controls.releaseBudget==="function");
  const reads=()=>page.evaluate(()=>window.controls.requests);
  const suffixCount=async suffix=>(await reads()).filter(r=>r.url.endsWith(suffix)).length;
  assert.equal((await reads()).length,1,"only the independent dashboard budget read is allowed on cold workspace entry");
  await page.getByRole("heading",{name:"Управление и диагностика кабинета"}).waitFor();
  const open=async label=>page.getByText(label,{exact:true}).click();
  await open("Открыть расходы и лимиты ИИ");
  await page.getByRole("heading",{name:"Расходы и лимиты ИИ"}).waitFor();
  assert.equal(await suffixCount("/ai-budget"),1,"same-scope concurrent budget read must coalesce");
  await page.evaluate(()=>{window.controls.holdBudget=false;window.controls.releaseBudget()});
  await page.getByRole("cell",{name:"42",exact:true}).waitFor();
  await open("Открыть решения владельца");
  await page.getByText("Сейчас ничего не ждёт вашего решения.").waitFor();
  await open("Открыть команду и роли");
  await page.getByText("101",{exact:true}).waitFor();
  await open("Открыть историю тарифов");
  await page.getByText("Изменений цен пока не было.").waitFor();
  await open("Открыть восстановление действий");
  await page.getByText("Нет действий, требующих восстановления.").waitFor();
  await open("Открыть обучение на результатах экспериментов");
  const learning=page.getByRole("region",{name:"Обучение на результатах экспериментов"});
  await learning.getByRole("combobox").nth(0).selectOption("x");
  await learning.getByRole("combobox").nth(1).selectOption("m");
  assert.equal((await reads()).length,6,"each selected administrative owner adds exactly one read");
  await open("Открыть команду и роли");
  await open("Открыть команду и роли");
  assert.equal((await reads()).length,6,"collapse/reopen must preserve pending operation identity and avoid automatic duplicate reads");
  const team=page.getByRole("region",{name:"Команда и роли"});
  // A deliberately ambiguous local action must retain its exact operation key
  // across a disclosure collapse; no request is actually sent to any service.
  await team.getByLabel("ID сотрудника (Telegram)").fill("303");
  await team.getByRole("button",{name:"Назначить роль"}).click();
  await team.getByRole("status").filter({hasText:"Результат неизвестен"}).waitFor();
  await open("Открыть команду и роли");
  await open("Открыть команду и роли");
  assert.equal(await team.getByLabel("ID сотрудника (Telegram)").inputValue(),"303");
  assert.equal(await page.evaluate(()=>window.controls.mutations.length),1);
  await team.getByRole("button",{name:"Назначить роль"}).click();
  await page.waitForFunction(()=>window.controls.mutations.length===2);
  const localAttempts=await page.evaluate(()=>window.controls.mutations);
  assert.deepEqual(localAttempts[0],localAttempts[1],"explicit retry must retain exact owner action and idempotency key");
  assert.equal(localAttempts[0][1].payload.business_id,"business-a");
  assert.equal(localAttempts[0][2]["X-API-Key"],"owner-a");
  assert.ok(localAttempts[0][2]["X-Idempotency-Key"].startsWith("role-"));
  await page.evaluate(()=>{window.controls.holdTeam=true});
  await team.getByRole("button",{name:"Обновить"}).click();
  await page.waitForFunction(()=>typeof window.controls.releaseTeam==="function");
  await page.evaluate(()=>{window.controls.setActive(false)});
  await team.getByRole("status").filter({hasText:"Проверяем доступ"}).waitFor();
  await page.evaluate(()=>{window.controls.holdTeam=false;window.controls.foreignTeam=true;window.controls.setActive(true)});
  await team.getByRole("alert").waitFor();
  assert.equal(await team.getByText("101",{exact:true}).count(),0);
  await page.evaluate(async()=>{window.controls.foreignTeam=false;window.controls.releaseTeam();await new Promise(resolve=>setTimeout(resolve,0))});
  assert.equal(await team.getByText("101",{exact:true}).count(),0,"superseded delayed response cannot republish owner data");
  await team.getByRole("button",{name:"Обновить"}).click();
  await team.getByText("101",{exact:true}).waitFor();
  await page.evaluate(()=>{window.controls.denyRecovery=true});
  const recovery=page.getByRole("region",{name:"Восстановление действий"});
  await recovery.getByRole("button",{name:"Обновить"}).click();
  await recovery.getByRole("alert").waitFor();
  assert.equal(await recovery.getByText("Нет действий, требующих восстановления.").count(),0,"denial is not an empty success");
  const oldCount=(await reads()).length;
  await page.evaluate(()=>window.controls.switchOwner("b"));
  await page.waitForFunction(n=>window.controls.requests.length===n+1,oldCount);
  assert.equal(await page.getByText("101",{exact:true}).count(),0);
  await open("Открыть команду и роли");
  await page.getByText("202",{exact:true}).waitFor();
  assert.deepEqual((await reads()).slice(oldCount).map(r=>r.key),["owner-b","owner-b"]);
  assert.equal(await page.evaluate(()=>window.controls.mutations.length),2,"only two explicit synthetic attempts, no automatic mutation");
  assert.deepEqual(errors,[]);
  console.log("owner control browser smoke: cold 1 dashboard read, 6 total after opening all controls; scope, denied reads and recovery verified (synthetic reads, no external effects)");
} finally {
  await browser?.close();
  await server?.close();
  await rm(dir,{recursive:true,force:true});
}
