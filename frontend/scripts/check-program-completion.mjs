// Actual isolated FastAPI backend and Chromium owner component; synthetic provider receipt only.
import assert from "node:assert/strict";
import { mkdtemp, writeFile, rm } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { createServer } from "vite";
import react from "@vitejs/plugin-react";
import { chromium } from "@playwright/test";
const root = fileURLToPath(new URL("../", import.meta.url));
const api = process.env.BAI_TEST_PROGRAM_API;
assert.match(api, /^https:\/\/127\.0\.0\.1:[0-9]+$/);
const key = process.env.BAI_TEST_PROGRAM_OWNER_KEY;
const customer = process.env.BAI_TEST_PROGRAM_CUSTOMER;
assert.ok(key && customer);
const dir = await mkdtemp(path.join(root, ".completion-smoke-"));
let server, browser;
try {
  await writeFile(path.join(dir, "index.html"), '<!doctype html><html><body><div id="root"></div><script type="module" src="./fixture.jsx"></script></body></html>');
  await writeFile(path.join(dir, "fixture.jsx"), `import React from "react";
import { createRoot } from "react-dom/client";
import { ProgramPublicationWorkspace } from "../src/ProgramPublicationWorkspace.jsx";
async function request(url, headers, body) {
  const response = await fetch(url, {headers: {...headers,...(body===undefined?{}:{"Content-Type":"application/json"})}, ...(body===undefined?{}:{method:"POST",body:JSON.stringify(body)})});
  const data = await response.json(); if (!response.ok) throw Error(data.detail || response.status); return data;
}
const key = ${JSON.stringify(key)};
const customers = [{customer_id:${JSON.stringify(customer)},status:"active",display_name:"Тестовый ученик",identities:[{status:"active",channel:"telegram",external_subject:"123456789"}]}];
createRoot(document.getElementById("root")).render(<ProgramPublicationWorkspace apiBase="/api" apiKey={key} tenantId="tenant-a" businessId="draft-biz" customers={customers} customerListStatus="ready" sendableProviders={["telegram_bot"]} getJson={(url,h)=>request(url,h)} postJson={(url,b,h)=>request(url,h,b)} onPrepareLessonSend={()=>{throw Error("no send permitted")}} onRefreshCustomers={()=>{}}/>);`);
  process.env.VITE_BAI_PROGRAM_LEARNER_PROGRESS = "true";
  server = await createServer({root,configFile:false,plugins:[react()],server:{host:"127.0.0.1",port:43752,strictPort:true,proxy:{"/api":{target:api,changeOrigin:true,secure:false,rewrite:p=>p.replace(/^\/api/,"")}}},logLevel:"error"});
  await server.listen();
  browser = await chromium.launch({executablePath:process.env.BAIOS_TEST_CHROMIUM || "/usr/bin/chromium",args:["--no-sandbox"]});
  const page = await browser.newPage({viewport:{width:1280,height:800}});
  const errors = []; page.on("pageerror",error=>errors.push(error.message));
  page.on("console",message=>{if(message.type()==="error") errors.push(message.text())});
  await page.goto(`http://127.0.0.1:43752/${path.basename(dir)}/index.html`);
  try { await page.getByText(/ждём подтверждения прохождения/).waitFor({timeout:15000}); }
  catch (error) { throw new Error(JSON.stringify({errors,body:await page.locator("body").innerText()}),{cause:error}); }
  const [receipt] = await Promise.all([page.waitForResponse(resp=>resp.url().endsWith("/api/actions/execute")&&resp.request().method()==="POST"),page.getByRole("button",{name:"Отметить пройденным"}).click()]);
  const result = await receipt.json(); assert.equal(receipt.status(),200); assert.equal(result.status,"verified",JSON.stringify(result));
  assert.equal(result.details.completion.enrollment_id,process.env.BAI_TEST_PROGRAM_ENROLLMENT);
  assert.equal(result.details.verification.external_outcome_verified,false);
  await page.getByLabel("Следующий шаг · Тестовый ученик").getByText(/Урок 2: Lesson 2/).waitFor();
  await page.getByText("✓ пройден",{exact:true}).waitFor();
  await page.reload();
  await page.getByText("✓ пройден",{exact:true}).waitFor();
  assert.equal(await page.getByRole("button",{name:"Отметить пройденным"}).count(),0);
  assert.deepEqual(errors,[]);
  console.log("REAL_PROGRAM_BROWSER_VERIFIED: owner click -> signed API -> durable completion -> next lesson after reload");
} finally { await browser?.close(); await server?.close(); await rm(dir,{recursive:true,force:true}); }
