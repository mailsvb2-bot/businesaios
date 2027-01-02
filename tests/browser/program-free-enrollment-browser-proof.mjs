import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium, expect} = await import(pathToFileURL(process.env.PW_MODULE));
const origin = new URL(process.env.PROOF_UI);
assert.equal(origin.protocol, "https:"); assert.equal(origin.hostname, "127.0.0.1");
const pin = process.env.PROOF_TLS_PIN; assert.match(pin, /^[A-Za-z0-9+/]{43}=$/);
const config = await fetch(origin.origin + "/__fixture__/scope").then(r => r.json());
const path = "/business-workspace/programs/" + config.program + "/enrollments";
const auth = {"X-API-Key": config.key};
const browser = await chromium.launch({executablePath: process.env.PROOF_CHROMIUM, chromiumSandbox: true, headless: true,
  args: ["--disable-dev-shm-usage", "--ignore-certificate-errors-spki-list=" + pin]});
try {
  for (const [index, width, height, mobile] of [[0, 1440, 900, false], [1, 390, 844, true]]) {
    const context = await browser.newContext({viewport:{width,height}, isMobile:mobile, hasTouch:mobile});
    const page = await context.newPage(); page.setDefaultTimeout(45000);
    const customer = config.customers[index];
    let posts=0, reads=0, lost=false, readFailed=false, unexpected=0, receipt=null;
    await page.route("**/*", async route => {
      const r=route.request(), url=new URL(r.url());
      if (url.origin !== origin.origin) { unexpected++; return route.abort(); }
      if (r.method()==="POST" && url.pathname===path) {
        posts++; assert.deepEqual(r.postDataJSON(), {customer_id:customer});
        const actual=await route.fetch(); assert.equal(actual.status(),200);
        receipt=await actual.json(); lost=true; return route.abort();
      }
      if (r.method()!=="GET") { unexpected++; return route.abort(); }
      if (url.pathname===path && lost) {
        reads++;
        if (mobile && !readFailed) { readFailed=true; return route.abort(); }
      }
      return route.continue();
    });
    try {
      await page.goto(origin.origin);
      const panel=page.getByRole("region",{name:"Программы обучения"});
      const programCard=panel.getByText("Программа бесплатного зачисления",{exact:true}).locator("..");
      await expect(programCard).toBeVisible();
      const selector=programCard.getByLabel("Выберите существующего клиента"), submit=programCard.getByRole("button",{name:"Зачислить без отправки материалов"});
      await expect(programCard.getByText("Зачислено: " + (index+1) + ".",{exact:false})).toBeVisible();
      await selector.selectOption(customer); await expect(submit).toBeEnabled(); await submit.click();
      if (mobile) {
        await expect(panel.getByText("Зачисление не удалось сверить.",{exact:false})).toBeVisible();
        await expect(submit).toBeDisabled();
        const recheck=programCard.getByRole("button",{name:"Проверить зачисление"});
        await recheck.click();
      }
      await expect(panel.getByText("Зачисление подтверждено по списку учеников.",{exact:false})).toBeVisible();
      await expect(programCard.getByText("Зачислено: " + (index+2) + ".",{exact:false})).toBeVisible();
      assert.equal(posts,1); assert.ok(reads >= (mobile ? 2 : 1)); assert.equal(unexpected,0);
      const readback=await page.request.get(origin.origin + path,{headers:auth});
      assert.equal(readback.status(),200);
      const rows=(await readback.json()).enrollments;
      assert.deepEqual(rows.filter(row => row.customer_id===customer),[receipt]);
      assert.equal(rows.length,index+2);
      assert.deepEqual(rows.find(row=>row.id===config.completed_enrollment.id),config.completed_enrollment);
      const completedRead=await page.request.get(origin.origin+path+"/"+config.completed_enrollment.id+"/provider-outcomes",{headers:auth});
      assert.equal(completedRead.status(),200); const completion=await completedRead.json();
      assert.equal(completion.outcomes.length,1); assert.equal(completion.completions.length,1);
      assert.equal(completion.completions[0].status,"completed"); assert.equal(completion.continuation.state,"completed");
      const count=await page.request.get(origin.origin+"/__fixture__/counts").then(r=>r.json());
      assert.deepEqual(count,{enrollments:index+2,outcomes:1});
      await page.reload();
      await expect(programCard.getByText("Зачислено: " + (index+2) + ".",{exact:false})).toBeVisible();
      assert.equal(await selector.locator('option[value="'+customer+'"]').evaluate(option => option.disabled), true);
      assert.equal(posts,1);
      console.log("SIGNED_COMPLETED_LEARNER_AND_ENROLLMENT_READBACK_OK",width,"one command, canonical receipt, reload, no provider delivery");
      // Exercise the existing owner draft's save, publish and archive. The
      // server commits each ordinary command but the browser loses its ACK.
      // Recovered state must come from the already-known canonical program.
      const draftPath="/business-workspace/program-drafts";
      const title=panel.getByLabel("Название программы");
      const createDraft=async (name)=>{
        await title.fill(name);
        await panel.getByLabel("Название урока").fill("Урок");
        await panel.getByRole("group",{name:"Урок 1"}).locator("select").selectOption("text");
        await panel.getByLabel("Ссылка HTTPS или идентификатор сохранённого материала").fill("Материал");
        await panel.getByRole("button",{name:"Сохранить черновик"}).click();
        await expect(panel.getByText("Черновик сохранён в",{exact:false})).toBeVisible();
        const rows=(await page.request.get(origin.origin+draftPath,{headers:auth}).then(r=>r.json())).drafts;
        const draft=rows.find(row=>row.title===name);
        assert.ok(draft); assert.equal(draft.revision,1); return draft;
      };
      let transition=null, transitionPosts=0, transitionReads=0, observed=null;
      await page.unroute("**/*");
      await page.route("**/*",async route=>{
        const r=route.request(), url=new URL(r.url());
        assert.equal(url.origin,origin.origin);
        if(transition && r.method()==="POST" && url.pathname===draftPath+"/"+transition.id){
          transitionPosts++; assert.equal(r.postDataJSON().action,transition.action);
          const actual=await route.fetch(); assert.equal(actual.status(),200);
          observed=await actual.json(); return route.abort();
        }
        if(transition && r.method()==="GET" && url.pathname==="/business-workspace/programs/"+transition.id){
          transitionReads++; assert.equal(transitionPosts,1);
        }
        return route.continue();
      });
      const recover=async(draft,action,click,confirmation)=>{
        transition={id:draft.id,action}; transitionPosts=0; transitionReads=0; observed=null;
        await click(); await expect(confirmation).toBeVisible({timeout:15000});
        assert.equal(transitionPosts,1); assert.equal(transitionReads,1);
        const actual=await page.request.get(origin.origin+"/business-workspace/programs/"+draft.id,{headers:auth});
        assert.equal(actual.status(),200); const row=await actual.json();
        assert.deepEqual(row,observed); assert.equal(row.revision,draft.revision+1);
        transition=null; return row;
      };
      const draft=await createDraft("Обычный черновик "+width);
      await title.fill("Изменённый черновик "+width);
      const saved=await recover(draft,"save",()=>panel.getByRole("button",{name:"Сохранить черновик"}).click(),
        panel.getByText("Черновик сохранён в",{exact:false}));
      assert.equal(saved.title,"Изменённый черновик "+width); assert.equal(saved.status,"draft");
      const published=await recover(saved,"publish",()=>panel.getByRole("button",{name:"Опубликовать черновик"}).click(),
        panel.getByText("Программа сохранена и опубликована",{exact:false}));
      assert.equal(published.status,"active"); assert.deepEqual(published.lessons,saved.lessons);
      const archived=await createDraft("Архивируемый черновик "+width);
      const archivedRow=await recover(archived,"archive",()=>panel.getByRole("listitem").filter({hasText:archived.title})
        .getByRole("button",{name:"Архивировать черновик"}).click(),panel.getByText("Черновик архивирован.",{exact:false}));
      assert.equal(archivedRow.status,"archived");
      await page.reload();
      await expect(panel.getByText(published.title,{exact:true})).toBeVisible();
      await expect(panel.getByText(archived.title,{exact:true})).toHaveCount(0);
      console.log("SIGNED_PROGRAM_DRAFT_TRANSITION_READBACK_OK",width,"save/publish/archive lost ACK, exact GET, no duplicate writes");

    } finally { await context.close(); }
  }
} finally { await browser.close(); }
