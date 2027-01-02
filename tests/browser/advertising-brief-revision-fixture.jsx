import {useCallback,useState} from "react";
import {createRoot} from "react-dom/client";
import {AdvertisingStudioWorkspace} from "../../frontend/src/AdvertisingStudioWorkspace.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
function Host(){
 const [name,setName]=useState("owner"),scope=config[name];
 const postJson=useCallback(async(url,body,headers)=>{const r=await fetch(url,{method:"POST",headers:{...headers,"Content-Type":"application/json"},body:JSON.stringify(body)});if(!r.ok)throw Error("fixture_http_"+r.status);return r.json();},[]);
 const getJson=useCallback(async(url,headers)=>{const r=await fetch(url,{headers,cache:"no-store"});if(!r.ok)throw Error("fixture_http_"+r.status);return r.json();},[]);
 return <main><button onClick={()=>setName(name==="owner"?"foreign":"owner")}>Сменить тестовый бизнес</button><AdvertisingStudioWorkspace apiBase={location.origin} apiKey={scope.key} tenantId={scope.tenant_id} businessId={scope.business_id} postJson={postJson} getJson={getJson}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
