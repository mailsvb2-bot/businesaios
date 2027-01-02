import assert from "node:assert/strict";
import {spawn,execFileSync} from "node:child_process";
import {mkdtemp,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join,resolve,dirname} from "node:path";
import {fileURLToPath} from "node:url";
import {setTimeout as delay} from "node:timers/promises";
import {createRequire} from "node:module";
import {chromium} from "@playwright/test";
import {proveSupportConsent} from "../../tests/browser/support-consent-browser-proof.mjs";
const root=resolve(dirname(fileURLToPath(import.meta.url)),"../..");
const temp=await mkdtemp(join(tmpdir(),"bai-support-consent-proof-"));
const require=createRequire(import.meta.url);
let server,browser,exited=false,exitPromise;
try{
 const esbuild=require("esbuild");
 await esbuild.build({entryPoints:[join(root,"tests/browser/support-consent-fixture.jsx")],
  bundle:true,format:"esm",outfile:join(temp,"bundle.js"),jsx:"automatic",
  nodePaths:[join(root,"frontend/node_modules")]});
 execFileSync("openssl",["req","-newkey","rsa:2048","-nodes","-x509","-days","1","-subj","/CN=127.0.0.1",
  "-addext","subjectAltName=IP:127.0.0.1","-keyout",join(temp,"key.pem"),"-out",join(temp,"cert.pem")],{stdio:"ignore"});
 server=spawn(process.env.BAIOS_TEST_PYTHON||"python3",[join(root,"tests/browser/support_consent_fixture.py"),temp],{
  cwd:root,env:{PATH:process.env.PATH||"",HOME:temp,LANG:"C.UTF-8",PYTHONPATH:root,
   ...(process.env.LD_LIBRARY_PATH?{LD_LIBRARY_PATH:process.env.LD_LIBRARY_PATH}:{}),
   PYTHONNOUSERSITE:"1",PYTHONDONTWRITEBYTECODE:"1",DATA_DIR:temp,BUSINESAIOS_HOME:temp,
   APP_ENV:"dev",ENV:"dev",BUSINESAIOS_ALLOW_NETWORK:"0"},
  stdio:["ignore","pipe","inherit"]});
 exitPromise=new Promise(resolve=>server.once("exit",()=>{exited=true;resolve()}));
 const port=await new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(Error("Fixture did not bind")),20000);
  let buffer="";
  server.stdout.on("data",chunk=>{buffer+=chunk.toString();const m=buffer.match(/SUPPORT_PROOF_PORT (\d+)/);if(m){clearTimeout(timer);resolve(Number(m[1]));}});
  server.once("error",error=>{clearTimeout(timer);reject(error)});
  server.once("exit",()=>{clearTimeout(timer);reject(Error("Fixture stopped"))});
 });
 assert.ok(port>0&&port<65536);
 browser=await chromium.launch({executablePath:process.env.BAIOS_TEST_CHROMIUM||undefined,args:["--no-sandbox","--disable-dev-shm-usage"]});
 // The local socket is bound before TLS startup; accept only this fixed origin.
 const origin="https://127.0.0.1:"+port;
 const startup=await browser.newContext({ignoreHTTPSErrors:true});
 try {
  for(let i=0;;i++){
   try{const response=await startup.request.get(origin+"/__fixture__/scope",{timeout:1000});if(response.ok())break;}catch{}
   if(i===20)throw Error("Fixture not ready");await delay(200);
  }
 }finally{await startup.close();}
 await proveSupportConsent(browser,origin);
}finally{
 if(browser)await browser.close();
 if(server&&!exited){
  server.kill("SIGTERM");
  await Promise.race([exitPromise,delay(3000,undefined,{ref:false})]);
  if(!exited){server.kill("SIGKILL");await exitPromise;}
 }
 await rm(temp,{recursive:true,force:true});
}
