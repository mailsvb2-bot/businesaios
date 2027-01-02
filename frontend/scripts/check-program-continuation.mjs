// Real Chromium rendering of the existing owner component. Provider responses
// are synthetic, so no message, payment, or paid API is ever executed.
import assert from "node:assert/strict";
import { mkdtemp, writeFile, rm } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { createServer } from "vite";
import react from "@vitejs/plugin-react";
import { chromium } from "@playwright/test";

const root = fileURLToPath(new URL("../", import.meta.url));
const dir = await mkdtemp(path.join(root, ".continuation-smoke-"));
let server, browser;
try {
  await writeFile(path.join(dir, "index.html"), '<!doctype html><html><body><div id="root"></div><script type="module" src="./fixture.jsx"></script></body></html>');
  await writeFile(path.join(dir, "fixture.jsx"), `import React from "react";
import { createRoot } from "react-dom/client";
import { ProgramPublicationWorkspace } from "../src/ProgramPublicationWorkspace.jsx";
const controls = window.controls = { phase: "waiting", catalogScope: "current", prepared: [], mutations: [] };
const program = {id:"program",tenant_id:"t",business_id:"b",status:"active",access_mode:"free",title:"Курс",lessons:[
  {position:1,title:"Первый",content_kind:"text",content_ref:"Материал 1"},
  {position:2,title:"Второй",content_kind:"text",content_ref:"Материал 2"}]};
const customers = ["a", "b"].map(id=>({customer_id:id,status:"active",display_name:id==="a"?"Анна":"Борис",identities:[{status:"active",channel:"telegram",external_subject:id}]}));
const enrollments = customers.map(c=>({id:"enroll-"+c.customer_id,customer_id:c.customer_id,tenant_id:"t",business_id:"b",program_id:program.id,enrolled_at_ms:1700000000000,status:"awaiting_delivery",progress:[{position:1,status:"pending"},{position:2,status:"pending"}]}));
async function getJson(url) {
  if(url.endsWith("/program-drafts"))return {drafts:[]};
  if(url.endsWith("/programs"))return {programs:[controls.catalogScope==="foreign"?{...program,business_id:"foreign"}:program]};
  if(url.endsWith("/enrollments"))return {enrollments};
  if(url.includes("enroll-b")||controls.phase==="failure")throw new Error("fixture failed read");
  const completed = controls.phase==="waiting"?[]:controls.phase==="finished"?[{lesson_position:1,status:"completed"},{lesson_position:2,status:"completed"}]:[{lesson_position:1,status:"completed"}];
  const outcomes = [{lesson_position:1,status:"provider_accepted"},...(controls.phase==="finished"?[{lesson_position:2,status:"provider_accepted"}]:[])];
  const continuation = controls.phase==="waiting"?{state:"awaiting_completion",lesson_position:1}:controls.phase==="finished"?{state:"completed",lesson_position:null}:{state:"requires_owner_review",lesson_position:2};
  return {outcomes,completions:completed,continuation,completion_action:{endpoint:"/actions/execute"}};
}
createRoot(document.getElementById("root")).render(<ProgramPublicationWorkspace apiBase="/fixture" apiKey="test-only" tenantId="t" businessId="b" customers={customers} customerListStatus="ready" sendableProviders={["telegram_bot"]} getJson={getJson} postJson={async(...args)=>{controls.mutations.push(args);throw new Error("mutation forbidden")}} onPrepareLessonSend={async x=>controls.prepared.push(x)} onRefreshCustomers={()=>{}} />);`);
  process.env.VITE_BAI_PROGRAM_LEARNER_PROGRESS = "true";
  server = await createServer({ root, configFile: false, plugins: [react()], server: { host: "127.0.0.1", port: 43291, strictPort: true }, logLevel: "error" });
  await server.listen();
  browser = await chromium.launch({ executablePath: process.env.BAIOS_TEST_CHROMIUM || undefined, args: ["--no-sandbox"] });
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(`http://127.0.0.1:43291/${path.basename(dir)}/index.html`);
  const anna = page.getByLabel("Следующий шаг · Анна");
  await anna.getByText(/ждём подтверждения прохождения/).waitFor();
  await page.getByRole("alert").filter({hasText:"Не удалось прочитать прогресс"}).waitFor();
  assert.equal(await page.getByLabel("Следующий шаг · Борис").count(), 0);
  await page.getByRole("row").filter({hasText:"Борис"}).getByText("Прогресс не проверен").waitFor();
  const refresh = page.getByRole("button", {name:"Обновить прогресс учеников"});
  await page.evaluate(() => { window.controls.phase = "ready"; });
  await refresh.click();
  await anna.getByText(/Урок 2: Второй/).waitFor();
  await anna.getByRole("button",{name:"Подготовить следующий урок"}).click();
  assert.deepEqual(await page.evaluate(() => window.controls.prepared), [{programId:"program",enrollmentId:"enroll-a",lessonPosition:2,channel:"telegram"}]);
  assert.equal(await anna.getByText(/Отправка материала не подтверждена/).count(),1);
  await page.evaluate(() => { window.controls.phase = "finished"; });
  await refresh.click();
  await anna.getByText("Программа завершена.").waitFor();
  assert.equal(await anna.getByRole("button",{name:"Подготовить следующий урок"}).count(),0);
  await page.evaluate(() => { window.controls.phase = "failure"; });
  await refresh.click();
  await page.getByRole("alert").filter({hasText:"Не удалось прочитать прогресс"}).waitFor();
  assert.equal(await anna.count(),0);
  const drafts = page.getByRole("button", {name:/Подготовить урок .* к отправке/});
  for(const button of await drafts.all())assert.equal(await button.isDisabled(),true);
  const catalogRefresh = page.getByRole("button", {name:"Обновить каталог"});
  await page.evaluate(() => { window.controls.catalogScope = "foreign"; });
  await catalogRefresh.click();
  await page.getByRole("alert").filter({hasText:"Некорректный список текущего бизнеса"}).waitFor();
  assert.equal(await page.getByText("Курс", {exact:true}).count(), 0);
  assert.equal(await anna.count(), 0);
  await page.evaluate(() => { window.controls.catalogScope = "current"; window.controls.phase = "ready"; });
  await catalogRefresh.click();
  await anna.getByText(/Урок 2: Второй/).waitFor();
  assert.deepEqual(await page.evaluate(() => window.controls.mutations), []);
  assert.deepEqual(errors,[]);
  console.log("program continuation browser smoke: passed (fake provider, no external effects)");
} finally {
  await browser?.close();
  await server?.close();
  await rm(dir, {recursive:true,force:true});
}
