// Real Chromium proves cold read budget of the existing owner surfaces.
// No provider, payment, message or backend mutation is performed.
import assert from "node:assert/strict";
import { mkdtemp, writeFile, rm } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { createServer } from "vite";
import react from "@vitejs/plugin-react";
import { chromium } from "@playwright/test";

const root = fileURLToPath(new URL("../", import.meta.url));
const dir = await mkdtemp(path.join(root, ".owner-surfaces-smoke-"));
let server, browser;
try {
  await writeFile(path.join(dir,"index.html"), '<!doctype html><html><body><div id="root"></div><script type="module" src="./fixture.jsx"></script></body></html>');
  await writeFile(path.join(dir,"fixture.jsx"), `import React,{useEffect,useMemo,useState} from "react";
import {createRoot} from "react-dom/client";
import {DeferredWorkspacePanel,useDeferredWorkspaceGeneration} from "../src/DeferredWorkspacePanel.jsx";
import {createInitialOwnerRead} from "../src/initialOwnerReads.js";
import {CommercialSalesWorkspace} from "../src/CommercialSalesWorkspace.jsx";
import {ProgramPublicationWorkspace} from "../src/ProgramPublicationWorkspace.jsx";
import {ServiceOperationsWorkspace} from "../src/ServiceOperationsWorkspace.jsx";
import {PublicationCalendarWorkspace} from "../src/PublicationCalendarWorkspace.jsx";
import {SupportCasesWorkspace} from "../src/SupportCasesWorkspace.jsx";
import {AcquisitionPlanner} from "../src/AcquisitionPlanner.jsx";
const c=window.controls={requests:[],mutations:[],ready:false,holdSupport:false};
const baseApi="/fixture";
async function getJson(url,headers){
  const key=headers["X-API-Key"], n=key==="owner-a"?"a":"b", base={tenant_id:"t-"+n,business_id:"b-"+n};
  c.requests.push({url,key});
  if(url.endsWith("/orders"))return {...base,orders:[]};
  if(url.endsWith("/leads"))return {...base,leads:[]};
  if(url.endsWith("/programs"))return {...base,programs:[]};
  if(url.endsWith("/program-drafts"))return {...base,drafts:[]};
  if(url.endsWith("/commercial/services"))return {...base,offerings:[],slots:[],booking_time_zone:"Europe/Moscow",offers_total:0,slots_total:0,booked_total:0};
  if(url.includes("/publications?page="))return {...base,publications:[],has_next:false,due:0,read_only:true,business_timezone:"Europe/Moscow"};
  if(url.endsWith("/support-cases")){
    if(c.holdSupport)await new Promise(resolve=>{c.releaseSupport=resolve});
    return {...base,cases:[{id:n,summary:"Случай "+n,category:"technical",status:"open",updated_at:"test"}]};
  }
  if(url.endsWith("/ads/budget"))throw Object.assign(Error("denied"),{httpStatus:403});
  throw Error("Unexpected read "+url);
}
async function postJson(...args){c.mutations.push(args);throw Error("mutation forbidden");}
function Fixture(){
  const [owner,setOwner]=useState("a"),[routed,setRouted]=useState(false),[active,setActive]=useState("home");
  c.switchOwner=setOwner;c.useRoute=route=>{setRouted(true);setActive(route)};c.openRoute=setActive;
  const apiKey="owner-"+owner,tenantId="t-"+owner,businessId="b-"+owner;
  const headers=useMemo(()=>({"X-API-Key":apiKey}),[apiKey]);
  const initialGetJson=useMemo(()=>createInitialOwnerRead(getJson,apiKey),[apiKey]);
  const props={apiBase:baseApi,apiKey,tenantId,businessId,getJson,initialGetJson,postJson};
  const scopeIdentity=useMemo(()=>({}),[apiKey,tenantId,businessId,routed]);
  const scope=useDeferredWorkspaceGeneration(scopeIdentity);
  const surface=(name,label,route,child)=><div hidden={routed&&active!==route}><DeferredWorkspacePanel key={scope+name} label={label} routed={routed} routeSelected={active===route}>{child}</DeferredWorkspacePanel></div>;
  useEffect(()=>{c.ready=true},[]);
  return <>
    {surface("finance","Открыть заказы и платежи","finance",<CommercialSalesWorkspace {...props} />)}
    {surface("services","Открыть предложения и записи","sales",<ServiceOperationsWorkspace {...props}/>)}
    {surface("publications","Открыть календарь публикаций","sales",<PublicationCalendarWorkspace {...props} baseApi={baseApi}/>)}
    {surface("programs","Открыть программы обучения","sales",<ProgramPublicationWorkspace {...props} customers={[]} sendableProviders={[]}/>)}
    {surface("support","Открыть обращения в поддержку","customers",<SupportCasesWorkspace {...props}/>)}
    <AcquisitionPlanner key={scope} enabled loadBudget={()=>getJson(baseApi+"/business-workspace/ads/budget",headers)} eventLandings={{tenantId,businessId,sessionKey:apiKey}} onExecute={postJson}/>
  </>;
}
createRoot(document.getElementById("root")).render(<Fixture/>);`);
  server = await createServer({root,configFile:false,plugins:[react()],server:{host:"127.0.0.1",port:43295,strictPort:true},logLevel:"error"});
  await server.listen();
  browser = await chromium.launch({executablePath:process.env.BAIOS_TEST_CHROMIUM || undefined,args:["--no-sandbox"]});
  const page=await browser.newPage();
  const errors=[];page.on("pageerror",error=>errors.push(error.message));
  await page.goto(`http://127.0.0.1:43295/${path.basename(dir)}/index.html`);
  await page.waitForFunction(()=>window.controls.ready);
  const reads=()=>page.evaluate(()=>window.controls.requests);
  assert.equal((await reads()).length,0,"unselected administrative/commercial surfaces must not read on cold entry");
  const open=label=>page.getByText(label,{exact:true}).click();
  await open("Открыть заказы и платежи");
  await page.getByRole("region",{name:"Заказы и платежи"}).getByLabel("Обращение клиента").waitFor();
  assert.equal((await reads()).length,4,"commercial orders, leads and catalog inputs");
  await open("Открыть предложения и записи");
  await page.getByRole("heading",{name:"Предложения и записи"}).waitFor();
  await page.waitForFunction(()=>window.controls.requests.length===5);
  await open("Открыть календарь публикаций");
  await page.getByRole("heading",{name:"Календарь публикаций"}).waitFor();
  await page.waitForFunction(()=>window.controls.requests.length===6);
  await open("Открыть программы обучения");
  const program=page.getByRole("region",{name:"Программы обучения"});
  await program.getByLabel("Название программы").fill("Сохранить черновик");
  await page.waitForFunction(()=>window.controls.requests.length===8);
  await open("Открыть программы обучения");
  await open("Открыть программы обучения");
  assert.equal(await program.getByLabel("Название программы").inputValue(),"Сохранить черновик");
  assert.equal((await reads()).length,8,"collapse cannot discard draft or reread");
  await open("Открыть локальные рекламные лимиты");
  await page.getByText(/Локальные рекламные лимиты пока недоступны/).waitFor();
  await page.waitForFunction(()=>window.controls.requests.length===9);
  await page.evaluate(()=>{window.controls.holdSupport=true});
  await open("Открыть обращения в поддержку");
  await page.waitForFunction(()=>typeof window.controls.releaseSupport==="function");
  assert.equal((await reads()).length,10);
  // Current owner changes before the previous owner's delayed response.
  await page.evaluate(()=>{window.controls.holdSupport=false;window.controls.switchOwner("b")});
  await open("Открыть обращения в поддержку");
  await page.getByText("Случай b",{exact:true}).waitFor();
  await page.evaluate(async()=>{window.controls.releaseSupport();await new Promise(r=>setTimeout(r,0))});
  assert.equal(await page.getByText("Случай a",{exact:true}).count(),0);
  assert.equal((await reads()).length,11);
  // Direct route entry must immediately open that surface and keep its state
  // on navigation, without requiring the long-page disclosure.
  await page.evaluate(()=>window.controls.useRoute("finance"));
  await page.getByRole("region",{name:"Заказы и платежи"}).getByLabel("Обращение клиента").waitFor();
  assert.equal((await reads()).length,15);
  await page.evaluate(()=>window.controls.openRoute("sales"));
  await page.getByRole("region",{name:"Программы обучения"}).getByLabel("Название программы").fill("Маршрут");
  await page.waitForFunction(()=>window.controls.requests.length===19);
  await page.evaluate(()=>window.controls.openRoute("finance"));
  await page.getByRole("region",{name:"Заказы и платежи"}).waitFor();
  assert.equal((await reads()).length,19);
  await page.evaluate(()=>window.controls.openRoute("sales"));
  assert.equal(await page.getByRole("region",{name:"Программы обучения"}).getByLabel("Название программы").inputValue(),"Маршрут");
  assert.equal((await reads()).length,19);
  assert.deepEqual(await page.evaluate(()=>window.controls.mutations),[]);
  assert.deepEqual(errors,[]);
  console.log("owner surfaces browser smoke: cold 0 selected-family reads; explicit panels 10, current owner and direct route retained verified (synthetic reads, no external effects)");
}finally{await browser?.close();await server?.close();await rm(dir,{recursive:true,force:true});}
