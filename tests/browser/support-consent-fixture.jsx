import React,{useState} from "react";
import {createRoot} from "react-dom/client";
import {SupportCasesWorkspace} from "../../frontend/src/SupportCasesWorkspace.jsx";
const config=await fetch("/__fixture__/scope",{cache:"no-store"}).then(response=>response.json());
async function call(url,headers,body){
 const response=await fetch(url,{headers:body?{...headers,"Content-Type":"application/json"}:headers,
  ...(body?{method:"POST",body:JSON.stringify(body)}:{}),cache:"no-store"});
 if(!response.ok)throw Error("HTTP "+response.status);
 return response.json();
}
const getJson=(url,headers)=>call(url,headers),postJson=(url,body,headers)=>call(url,headers,body);
function Host(){const [scope,setScope]=useState("a");return <main>
 <button onClick={()=>setScope(old=>old==="a"?"b":"a")}>Сменить тестового владельца</button>
 <SupportCasesWorkspace apiBase="" apiKey={config[scope].key} getJson={getJson} postJson={postJson}/>
 </main>;}
createRoot(document.getElementById("root")).render(<Host/>);
