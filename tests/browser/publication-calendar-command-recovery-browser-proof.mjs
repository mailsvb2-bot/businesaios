import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect:baseExpect}=await import(pathToFileURL(process.env.PW_MODULE));
const expect=baseExpect.configure({timeout:45000});
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const state=()=>fetch(origin.origin+"/__fixture__/state").then(r=>r.json());
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,
 args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try {
 for(const [index,width] of [1440,390].entries()){
  const id=config.selected[index],title="Fixture 0"+index;
  const before=await state();
  const context=await browser.newContext({viewport:{width,height:900},isMobile:width===390,hasTouch:width===390});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  const writes=[];let lose=true;
  await page.route('**/*',route=>new URL(route.request().url()).origin===origin.origin?route.continue():route.abort());
  page.on('dialog',dialog=>dialog.accept());
  await page.route('**/actions/execute',async route=>{
   writes.push({body:route.request().postDataJSON(),key:route.request().headers()['x-idempotency-key']});
   const actual=await route.fetch();assert.equal(actual.status(),200);
   const payload=await actual.json();assert.equal(payload.status,'verified');assert.equal(payload.details.publication_result.external_publication_verified,false);
   if(lose){lose=false;return route.abort('failed');}
   return route.fulfill({response:actual});
  });
  await page.goto(origin.origin);
  const panel=page.getByRole('region',{name:'Календарь публикаций'}),article=panel.getByRole('article');
  const schedule=article.getByLabel('Время публикации в часовом поясе бизнеса');
  const saveSchedule=article.getByRole('button',{name:'Сохранить расписание'});
  await panel.getByRole('button',{name:new RegExp(title+' —')}).click();
  await schedule.fill(`2090-02-${16+index}T10:00`);
  await saveSchedule.click();
  await expect(panel.getByRole('button',{name:new RegExp(title+' —.*Запланирована')})).toBeVisible();
  assert.equal((await state()).rows.find(r=>r.pub_id===id).revision,2);
  assert.equal((await state()).count,before.count+1);
  if(process.env.PROOF_BASELINE==='1'){
   await expect(panel.getByText('Ответ не получен. Календарь перечитывается; повтор автоматически не выполняется.')).toBeVisible();
   await expect(saveSchedule).toBeEnabled();
   await schedule.fill(`2090-03-${16+index}T10:00`);await saveSchedule.click();
   await expect(panel.getByText(new RegExp('Последняя подтверждённая операция: '+title+' .* ревизия 3'))).toBeVisible();
   assert.equal((await state()).count,before.count+2);assert.notEqual(writes[0].key,writes[1].key);
   console.log('BASELINE_PUBLICATION_UNKNOWN_ACCEPTS_NEW_COMMAND',width,'committed original + replacement revision3');
   await context.close();continue;
  }
  const recovery=panel.getByRole('region',{name:'Сверка предыдущей операции'});
  await expect(recovery).toBeVisible();
  await expect(recovery.getByText(title,{exact:true})).toBeVisible();
  await expect(recovery.getByText(new RegExp(`2090-02-${16+index} 10:00`))).toBeVisible();
  await expect(saveSchedule).toBeDisabled();
  await expect(panel.getByRole('button',{name:'Сохранить черновик'})).toBeDisabled();
  await expect(schedule).toBeDisabled();
  await panel.getByRole('button',{name:'Обновить календарь'}).click();
  await expect(recovery).toBeVisible();assert.equal(writes.length,1);
  await recovery.getByRole('button',{name:'Повторить исходную операцию'}).click();
  await expect(panel.getByText(new RegExp('Последняя подтверждённая операция: '+title+' .* ревизия 2'))).toBeVisible();
  await expect(recovery).toHaveCount(0);assert.deepEqual(writes[0],writes[1]);
  assert.equal((await state()).count,before.count+1);
  await expect(article.getByRole('button',{name:'Снять с расписания'})).toBeVisible();
  // Fresh command after confirmed original: a new draft loses its first ACK.
  const draftTitle='Frozen new publication '+width,draftBody='Synthetic content '+width;
  await panel.getByLabel('Заголовок публикации').fill(draftTitle);
  await panel.getByLabel('Текст публикации').fill(draftBody);
  lose=true;await panel.getByRole('button',{name:'Сохранить черновик'}).click();
  await expect(recovery).toBeVisible();
  await expect(panel.getByLabel('Заголовок публикации')).toBeDisabled();
  await expect(recovery.getByRole('button',{name:'Повторить исходную операцию'})).toBeEnabled();
  await recovery.getByRole('button',{name:'Повторить исходную операцию'}).click();
  await expect(panel.getByText(new RegExp('Последняя подтверждённая операция: '+draftTitle+' .* ревизия 1'))).toBeVisible();
  await expect(article.getByRole('heading',{name:draftTitle})).toBeVisible();
  assert.deepEqual(writes[2],writes[3]);
  const after=await state();assert.equal(after.count,before.count+2);
  assert.equal(after.rows.filter(row=>row.title===draftTitle).length,1);
  // A known deliberate fresh command is allowed without repeating the old one.
  await panel.getByLabel('Заголовок публикации').fill('Deliberate new '+width);
  await panel.getByLabel('Текст публикации').fill('Independent synthetic content');
  lose=true;await panel.getByRole('button',{name:'Сохранить черновик'}).click();
  await expect(recovery).toBeVisible();
  await recovery.getByRole('button',{name:'Не повторять исходную операцию'}).click();
  await expect(recovery).toHaveCount(0);assert.equal(writes.length,5);
  await expect(panel.getByLabel('Заголовок публикации')).toBeEnabled();
  assert.equal((await state()).count,before.count+3);
  await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();
  await expect(panel.getByRole('button',{name:/Fixture 00 —/})).toBeVisible();
  await expect(panel.getByText(draftTitle,{exact:false})).toHaveCount(0);
  assert.equal(writes.length,5);
  console.log('PUBLICATION_COMMAND_RECOVERY_SIGNED',width,'schedule+add exact keys; 3 durable facts; explicit abandon; foreign scope; no external send');
  await context.close();
 }
}finally{await browser.close();}
