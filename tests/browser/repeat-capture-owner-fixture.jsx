import {useCallback,useState} from "react";
import {createRoot} from "react-dom/client";
import {CommercialSalesWorkspace} from "../../frontend/src/CommercialSalesWorkspace.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
function Host(){
 const [name,setName]=useState("owner"),scope=config[name];
 const getJson=useCallback(async(url,headers)=>{const r=await fetch(url,{headers,credentials:"include"});if(!r.ok)throw Error("fixture_http_"+r.status);return r.json();},[]);
 const postJson=useCallback(async()=>{throw Error("read_only_browser_proof");},[]);
 return <main><button onClick={()=>setName("owner")}>Первый владелец</button><button onClick={()=>setName("foreign")}>Другой бизнес</button><CommercialSalesWorkspace apiBase={location.origin} apiKey={scope.key} tenantId={scope.tenant_id} businessId={scope.business_id} getJson={getJson} postJson={postJson}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
