import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
const {chromium,expect:baseExpect}=await import(pathToFileURL(process.env.PW_MODULE));
const expect=baseExpect.configure({timeout:45000});
const origin=new URL(process.env.PROOF_UI);
assert.equal(origin.protocol,"https:");assert.equal(origin.hostname,"127.0.0.1");
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const config=await fetch(origin.origin+"/__fixture__/scope").then(r=>r.json());
const state=()=>fetch(origin.origin+"/__fixture__/state").then(r=>r.json());
const url=origin.origin+"/business-workspace/publications";
const headers={"X-API-Key":config.owner.key},foreign={"X-API-Key":config.other.key};
const get=async(id,key=headers)=>fetch(url+"?publication_id="+encodeURIComponent(id),{headers:key});
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,
 args:["--disable-dev-shm-usage","--ignore-certificate-errors-spki-list="+pin]});
try {
 for(const [index,width] of [1440,390].entries()){
  const id=config.selected[index],title="Fixture 0"+index;
  const before=await state(),current=await get(id);assert.equal(current.status,200);assert.equal((await current.json()).page,0);
  assert.equal((await get(id,foreign)).status,404);assert.equal((await get(id,{})).status,401);
  const context=await browser.newContext({viewport:{width,height:900},isMobile:width===390,hasTouch:width===390});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  const writes=[],locators=[]; let miss=index===1;
  page.on('dialog',dialog=>dialog.accept());
  await page.route('**/actions/execute',async route=>{writes.push(route.request().postDataJSON());await route.continue();});
  await page.route('**/business-workspace/publications?*',async route=>{
    const request=new URL(route.request().url()),selected=request.searchParams.get('publication_id');
    if(selected){locators.push(selected);if(miss){miss=false;await route.abort('failed');return;}}
    await route.continue();
  });
  await page.goto(origin.origin);const panel=page.getByRole('region',{name:'Календарь публикаций'});
  const article=panel.getByRole('article');
  await panel.getByRole('button',{name:new RegExp(title+' —')}).click();
  await article.getByLabel('Время публикации в часовом поясе бизнеса').fill(`2090-01-${16+index}T10:00`);
  await article.getByRole('button',{name:'Сохранить расписание'}).click();
  await expect(panel.getByText('Календарь изменён. Внешняя отправка не запускалась.')).toBeVisible();
  await expect(panel.getByText(new RegExp('Последняя подтверждённая операция: '+title+' .* ревизия 2'))).toBeVisible();
  if(index===1){
    await expect(panel.getByText(/Текущий календарь не подтверждён/)).toBeVisible();
    await expect(article).toHaveCount(0);assert.equal(writes.length,1);
    await panel.getByRole('button',{name:'Обновить календарь'}).click();
  }
  await expect(article.getByRole('heading',{name:title})).toBeVisible();
  await expect(article.getByRole('button',{name:'Снять с расписания'})).toBeVisible();
  await expect(panel.getByRole('button',{name:new RegExp(title+' —.*Запланирована')})).toBeVisible();
  assert.equal(writes.length,1);assert.deepEqual(locators,index===1?[id,id]:[id]);
  const after=await state(),row=after.rows.find(row=>row.pub_id===id);
  assert.equal(after.count,before.count+1);assert.equal(row.revision,2);assert.equal(row.status,'scheduled');
  const exact=await get(id);assert.equal(exact.status,200);const located=await exact.json();assert.equal(located.page,1);assert.deepEqual(located.publications.find(r=>r.pub_id===id),row);
  await panel.getByRole('button',{name:'Назад'}).click();await expect(panel.getByText(new RegExp('Последняя подтверждённая операция: '+title))).toBeVisible();
  await expect(panel.getByRole('button',{name:/Fixture 03 —/})).toBeVisible();
  await panel.getByLabel('Заголовок публикации').fill('Unsubmitted source draft');
  await panel.getByLabel('Текст публикации').fill('Unsubmitted source text');
  await panel.getByLabel('Канал публикации').selectOption('vk');
  await page.getByRole('button',{name:'Сменить бизнес с исходным ключом'}).click();
  await expect(panel.getByText(/Последняя подтверждённая операция/)).toHaveCount(0);
  await expect(panel.getByText(/Текущий календарь не подтверждён/)).toBeVisible();
  await expect(panel.getByRole('button',{name:/Fixture 03 —/})).toHaveCount(0);
  await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();
  await expect(panel.getByText(/Последняя подтверждённая операция/)).toHaveCount(0);
  await expect(panel.getByRole('button',{name:/Fixture 03 —/})).toBeVisible();
  await expect(panel.getByLabel('Заголовок публикации')).toHaveValue('');
  await expect(panel.getByLabel('Текст публикации')).toHaveValue('');
  await expect(panel.getByLabel('Канал публикации')).toHaveValue('telegram');
  await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();
  await expect(panel.getByRole('button',{name:/Fixture 00 —/})).toBeVisible();
  await expect(panel.getByRole('button',{name:/Fixture 03 —/})).toHaveCount(0);
  assert.equal(writes.length,1);
  console.log(`PUBLICATION_LOCATOR_SIGNED ${width}: one verified POST, canonical page=1, revision=2, locators=${locators.length}, retained historical receipt, foreign/unauth denied`);
  await context.close();
 }
}finally{await browser.close();}
