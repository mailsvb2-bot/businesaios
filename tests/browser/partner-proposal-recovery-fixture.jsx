import {useMemo,useState} from "react";
import {createRoot} from "react-dom/client";
import {PartnerOpportunityWorkspace} from "../../frontend/src/PartnerOpportunityWorkspace.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
async function postJson(url,body,headers){
 const response=await fetch(url,{method:"POST",headers:{...headers,"Content-Type":"application/json"},body:JSON.stringify(body)});
 if(!response.ok)throw Object.assign(Error(`HTTP ${response.status}`),{httpStatus:response.status,serverResponded:true});
 return response.json();
}
function Host(){
 const [name,setName]=useState("owner"),[scopeOnly,setScopeOnly]=useState(false),scope=config[name];
 const businessId=scopeOnly?config.foreign.business_id:scope.business_id;
 const auth=useMemo(()=>({"X-API-Key":scope.key}),[scope.key]);
 return <main><button type="button" onClick={()=>{setScopeOnly(false);setName(name==="owner"?"foreign":"owner");}}>Сменить тестовый бизнес</button><button type="button" onClick={()=>setScopeOnly(old=>!old)}>Сменить область до обновления сессии</button><PartnerOpportunityWorkspace tenantId={scope.tenant_id} businessId={businessId} endpoint={location.origin+"/business-workspace/commercial"} auth={auth} postJson={postJson}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
