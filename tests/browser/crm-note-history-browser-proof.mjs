import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,'https:');assert.equal(origin.hostname,'127.0.0.1');
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:['--disable-dev-shm-usage','--ignore-certificate-errors-spki-list='+pin]});
try{
 for(const [name,width,height,mobile] of [['desktop',1440,900,false],['mobile',390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,timezoneId:'Europe/Berlin'});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  let writes=0;await page.route('**/*',route=>{if(new URL(route.request().url()).origin!==origin.origin)return route.abort();if(route.request().method()!=='GET'){writes++;return route.abort();}return route.continue();});
  try{
   await page.goto(origin.origin);const notes=page.getByRole('region',{name:'История заметок обращения',exact:true});
   const lead=page.getByRole('button',{name:'telegram · qualified · активен',exact:false});await lead.click();await notes.waitFor();
   await expect(notes.getByText('Owner observation 00',{exact:false})).toBeHidden();await notes.getByRole('button',{name:'Показать всю историю'}).click();await notes.getByText('Страница 1 · есть более ранние записи.',{exact:true}).waitFor();
   await expect(notes.getByText('<redacted>',{exact:false})).toBeVisible();await expect(notes.getByText('fixture@example.invalid',{exact:false})).toBeHidden();
   await notes.getByRole('button',{name:'Далее',exact:true}).click();await notes.getByText('Страница 2 · конец истории.',{exact:true}).waitFor();await expect(notes.getByText('Owner observation 00',{exact:false})).toBeVisible();
   assert.equal((await page.request.post(origin.origin+'/__fixture__/concurrent-note/'+name)).status(),200);
   await notes.getByRole('button',{name:'Назад',exact:true}).click();await expect(notes.getByRole('alert')).toContainText('История не подтверждена',{timeout:45000});await expect(notes.getByText('Owner observation 00',{exact:false})).toBeHidden();
   await notes.getByRole('button',{name:'Обновить карточку'}).click();await notes.getByText('New current observation '+name,{exact:false}).waitFor();await notes.getByRole('button',{name:'Показать всю историю'}).click();await notes.getByText('Страница 1 · есть более ранние записи.',{exact:true}).waitFor();
   await page.getByRole('button',{name:'telegram · lost · закрыт',exact:false}).click();await notes.getByText('Archived historical observation',{exact:false}).waitFor();await notes.getByRole('button',{name:'Показать всю историю'}).click();await notes.getByText('Страница 1 · конец истории.',{exact:true}).waitFor();
   await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();await page.getByRole('button',{name:'telegram · lost · активен',exact:false}).click();await notes.getByText('Foreign fixture observation',{exact:false}).waitFor();await expect(notes.getByText('Archived historical observation',{exact:false})).toBeHidden();assert.equal(writes,0);
   console.log('CRM_NOTE_HISTORY_BROWSER_OK',name,'all_pages revision_conflict refresh archived_history exact_scope redaction no_ui_writes');
  }finally{await context.close();}
 }
}finally{await browser.close()}
