import {useCallback,useState} from "react";
import {createRoot} from "react-dom/client";
import {BusinessDiscoveryPanel} from "../../frontend/src/BusinessDiscoveryPanel.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
function Host(){
 const [scope,setScope]=useState(config.owner);
 const load=useCallback(async()=>{const r=await fetch("/business-workspace/discovery",{headers:{"X-API-Key":scope.key}});if(!r.ok)throw Error("read");return r.json();},[scope]);
 const assert=useCallback(async(body,key)=>{const r=await fetch("/business-workspace/discovery/assertions",{method:"POST",headers:{"X-API-Key":scope.key,"X-Idempotency-Key":key,"Content-Type":"application/json"},body:JSON.stringify(body)});if(!r.ok)throw Error("write");return r.json();},[scope]);
 return <main><button type="button" onClick={()=>setScope(current=>current.business_id===config.owner.business_id?config.other:config.owner)}>Сменить тестовый бизнес</button><BusinessDiscoveryPanel key={scope.tenant_id+":"+scope.business_id} enabled tenantId={scope.tenant_id} businessId={scope.business_id} sessionKey={scope.key} onLoad={load} onAssert={assert}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
