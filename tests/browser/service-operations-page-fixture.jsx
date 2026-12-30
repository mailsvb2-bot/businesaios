import {useCallback,useState} from "react";
import {createRoot} from "react-dom/client";
import {ServiceOperationsWorkspace} from "../../frontend/src/ServiceOperationsWorkspace.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
function Host(){
 const [name,setName]=useState("owner"),scope=config[name];
 const getJson=useCallback(async(url,headers)=>{const r=await fetch(url,{headers,credentials:"include"});if(!r.ok)throw Error("fixture_http_"+r.status);return r.json();},[]);
 const postJson=useCallback(async(url,body,headers)=>{const r=await fetch(url,{method:"POST",headers:{...headers,"Content-Type":"application/json"},body:JSON.stringify(body),credentials:"include"});if(!r.ok)throw Error("fixture_http_"+r.status);return r.json();},[]);
 return <main><button onClick={()=>setName("owner")}>Первый владелец</button><button onClick={()=>setName("foreign")}>Другой бизнес</button><ServiceOperationsWorkspace apiBase={location.origin} apiKey={scope.key} tenantId={scope.tenant_id} businessId={scope.business_id} getJson={getJson} postJson={postJson}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
