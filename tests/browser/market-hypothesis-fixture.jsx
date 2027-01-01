import {useCallback,useState} from "react";
import {createRoot} from "react-dom/client";
import {PublicMarketObservationPanel} from "../../frontend/src/BusinessIntelligencePanel.jsx";
import {AcquisitionPlanner} from "../../frontend/src/AcquisitionPlanner.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
function Host(){
  const [name,setName]=useState("owner"), scope=config[name];
  const load=useCallback(async()=>{
    const response=await fetch("/business-workspace/acquisition/market-observations",{headers:{"X-API-Key":scope.key},credentials:"include"});
    if(!response.ok)throw Error("fixture_http_"+response.status);return response.json();
  },[scope]);
  const execute=useCallback(async(body,key)=>{
    const response=await fetch("/actions/execute",{method:"POST",headers:{"Content-Type":"application/json","X-API-Key":scope.key,"X-Action-ID":key,"X-Idempotency-Key":key},body:JSON.stringify(body),credentials:"include"});
    if(!response.ok)throw Error("fixture_http_"+response.status);return response.json();
  },[scope]);
  const candidateRequest=useCallback(async(body)=>{
    const response=await fetch("/business-workspace/discovery/public-market-candidates",{method:body?"POST":"GET",headers:{"X-API-Key":scope.key,...(body?{"Content-Type":"application/json"}:{})},...(body?{body:JSON.stringify(body)}:{})});
    if(!response.ok)throw Error("fixture_http_"+response.status);
    return response.json();
  },[scope]);
  const historyProof=new URLSearchParams(location.search).get("historical")==="1";
  return <main><button type="button" onClick={()=>setName("owner")}>Первый владелец</button><button type="button" onClick={()=>setName("actor")}>Другой владелец</button><button type="button" onClick={()=>setName("foreign")}>Другой бизнес</button><div aria-label="Текущая сессия">{name}</div>{historyProof&&<PublicMarketObservationPanel key={scope.key} enabled tenantId={scope.tenant_id} businessId={scope.business_id} sessionKey={scope.key} onQualify={candidateRequest} onListCandidates={()=>candidateRequest()} onLoadHistorical={load}/>}<AcquisitionPlanner enabled marketObservation={{tenantId:scope.tenant_id,businessId:scope.business_id,sessionKey:scope.key,load}} onExecute={execute}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
