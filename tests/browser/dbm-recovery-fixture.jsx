import {useCallback,useState} from "react";
import {createRoot} from "react-dom/client";
import {DiscoverBuildMeasurePanel} from "../../frontend/src/DiscoverBuildMeasurePanel.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
function Host(){
 const [scope,setScope]=useState(config.owner);
 const request=useCallback(async(path,body,key)=>{
   const headers={"X-API-Key":scope.key,...(body===undefined?{}:{"Content-Type":"application/json","X-Idempotency-Key":key})};
   const r=await fetch("/business-workspace/"+path,{method:body===undefined?"GET":"POST",headers,body:body===undefined?undefined:JSON.stringify(body)});
   if(!r.ok)throw Object.assign(Error("fixture_http_error"),{serverResponded:true,httpStatus:r.status});return r.json();
 },[scope]);
 const discover=useCallback(()=>request("process-opportunities"),[request]);
 const observe=useCallback((body,key)=>request("process-observations",body,key),[request]);
 const build=useCallback((op,body,key)=>request("process-opportunities/"+encodeURIComponent(op.opportunity_id)+"/blueprint",body,key),[request]);
 const decide=useCallback((id,key)=>request("process-blueprints/"+encodeURIComponent(id)+"/decision",{},key),[request]);
 const measure=useCallback(id=>request("process-blueprints/"+encodeURIComponent(id)+"/measurement"),[request]);
 return <main><button type="button" onClick={()=>setScope(current=>current.business_id===config.owner.business_id?config.other:config.owner)}>Сменить тестовый бизнес</button><DiscoverBuildMeasurePanel key={scope.tenant_id+":"+scope.business_id} enabled tenantId={scope.tenant_id} businessId={scope.business_id} sessionKey={scope.key} onDiscover={discover} onRecordObservation={observe} onBuild={build} onRunBlueprintDecision={decide} onMeasure={measure}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
