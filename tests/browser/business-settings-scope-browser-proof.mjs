import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
const {chromium,expect}=await import(pathToFileURL(process.env.PW_MODULE));
const origin=new URL(process.env.PROOF_UI);assert.equal(origin.protocol,'https:');assert.equal(origin.hostname,'127.0.0.1');
const pin=process.env.PROOF_TLS_PIN;assert.match(pin,/^[A-Za-z0-9+/]{43}=$/);
const browser=await chromium.launch({executablePath:process.env.PROOF_CHROMIUM,chromiumSandbox:true,headless:true,args:['--disable-dev-shm-usage','--ignore-certificate-errors-spki-list='+pin]});
try{
 for(const [name,width,height,mobile] of [['desktop',1440,900,false],['mobile',390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile});
  const page=await context.newPage();page.setDefaultTimeout(45000);
  let writes=0;await page.route('**/*',route=>{if(new URL(route.request().url()).origin!==origin.origin)return route.abort();if(route.request().method()!=='GET'){writes++;return route.abort();}return route.continue();});
  try{
   await page.goto(origin.origin);const panel=page.getByRole('region',{name:'Настройки',exact:true});
   const expectSettings=async(bid)=>{
     await panel.getByText('ID бизнеса: '+bid,{exact:false}).waitFor();
     await expect(panel.getByText('offer_url = https://'+bid+'.invalid',{exact:true})).toBeVisible({timeout:45000});
     await expect(panel.getByText('offer_url = https://'+(bid==='studio'?'service':'studio')+'.invalid',{exact:true})).toBeHidden();
     await expect(panel.getByText('partner_budget_limit_minor.rub = '+(bid==='studio'?'1000':'2000'),{exact:true})).toBeVisible();
     await expect(panel.getByText('retention_days = '+(bid==='studio'?'15':'30'),{exact:true})).toBeVisible();
     await expect(panel.getByText('other_only = Service only',{exact:true}))[bid==='studio'?'toBeHidden':'toBeVisible']();
     await expect(panel.getByRole('heading',{name:'Исторические настройки организации',exact:true})).toBeVisible();
     await expect(panel.getByText('greeting = Legacy tenant greeting',{exact:true})).toBeVisible();
     await expect(panel.getByText('offer_url = https://legacy.invalid',{exact:true})).toBeHidden();
     assert.equal(await panel.getByLabel('Название бизнеса').inputValue(),bid==='studio'?'Studio A':'Service B');
   };
   await expectSettings('studio');await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();await expectSettings('service');await page.getByRole('button',{name:'Сменить тестовый бизнес'}).click();await expectSettings('studio');assert.equal(writes,0);
   console.log('BUSINESS_SETTINGS_SCOPE_BROWSER_OK',name,'exact_business_switch legacy_separated no_write');
  }finally{await context.close();}
 }
}finally{await browser.close()}
