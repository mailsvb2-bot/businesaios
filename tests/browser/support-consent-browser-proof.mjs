import assert from "node:assert/strict";
export async function proveSupportConsent(browser,origin){
 for(const [name,width,height,mobile] of [["desktop",1440,900,false],["mobile",390,844,true]]){
  const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,ignoreHTTPSErrors:true});
  const page=await context.newPage();
  let writes=[],dropPost=false,dropAudit=false,staleAudit=false,actualAudits=[];
  try{
   await page.route("**/*",async route=>{
    const req=route.request(),url=new URL(req.url());
    if(url.origin!==origin)return route.abort();
    if(req.method()==="POST"){
     assert.match(url.pathname,/\/support-cases\/.+\/(grant|revoke)-access$/);
     writes.push({path:url.pathname,body:req.postDataJSON()});
     const response=await route.fetch();assert.equal(response.status(),200);
     if(dropPost){dropPost=false;return route.abort();}
     return route.fulfill({response});
    }
    assert.equal(req.method(),"GET");
    if(url.pathname.endsWith("/access")){
     const response=await route.fetch();assert.equal(response.status(),200);
     const value=await response.json();actualAudits.push(value);
     if(dropAudit){dropAudit=false;return route.abort();}
     if(staleAudit){staleAudit=false;return route.fulfill({json:{...value,fact_revision:0,total:0,entries:[],truncated:false}});}
     return route.fulfill({response});
    }
    return route.continue();
   });
   await page.goto(origin);
   const item=page.getByText("Fixture case "+(mobile?"b":"a"),{exact:true});
   // The second viewport uses a fresh case, not a reset of earlier evidence.
   if(mobile)await page.getByRole("button",{name:"Сменить тестового владельца"}).click();
   await item.waitFor();
   const check=page.getByRole("button",{name:"Проверить диагностический доступ"});
   await check.click();
   const grant=page.getByRole("button",{name:"Разрешить ограниченную диагностику"});
   const revoke=page.getByRole("button",{name:"Отозвать согласие"});
   await grant.waitFor();
   if(mobile)dropPost=true;else dropAudit=true;
   await grant.click();
   const pending=page.getByRole("region",{name:"Сверка согласия на диагностику"});
   await pending.waitFor();assert.equal(writes.length,1);
   assert.equal(await grant.count(),0);assert.equal(await revoke.count(),0);
   if(mobile){
    await pending.getByRole("button",{name:"Повторить исходную команду согласия"}).click();
    await revoke.waitFor();assert.equal(writes.length,2);assert.deepEqual(writes[0],writes[1]);
   }else{
    staleAudit=true;
    await pending.getByRole("button",{name:"Повторить проверку журнала"}).click();
    await page.getByRole("alert").waitFor();
    assert.equal(await revoke.count(),0);assert.equal(writes.length,1);
    await pending.getByRole("button",{name:"Повторить проверку журнала"}).click();
    await revoke.waitFor();assert.equal(writes.length,1);
   }
   assert.equal(actualAudits.at(-1).active,true);
   assert.equal(actualAudits.at(-1).total,1);
   dropAudit=true;const before=writes.length;
   await revoke.click();await pending.getByRole("button",{name:"Повторить проверку журнала"}).waitFor();
   assert.equal(await revoke.count(),0);assert.equal(await grant.count(),0);
   await pending.getByRole("button",{name:"Повторить проверку журнала"}).click();
   await grant.waitFor();assert.equal(writes.length,before+1);
   assert.equal(actualAudits.at(-1).active,false);assert.equal(actualAudits.at(-1).reason,"revoked");
   assert.deepEqual(actualAudits.at(-1).entries.map(x=>x.action),["granted","revoked"]);
   await page.getByRole("button",{name:"Сменить тестового владельца"}).click();
   await page.getByText("Fixture case "+(mobile?"a":"b"),{exact:true}).waitFor();
   assert.equal(await item.count(),0);
   assert.equal(await revoke.count(),0);assert.equal(await grant.count(),0);
   console.log("SIGNED_SUPPORT_CONSENT_BROWSER_OK",name,"writes",writes.length,"events",actualAudits.at(-1).total);
  }finally{await context.close();}
 }
}
