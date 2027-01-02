import {useCallback,useState} from "react";
import {createRoot} from "react-dom/client";
import {CommercialSalesWorkspace} from "../../frontend/src/CommercialSalesWorkspace.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
const initial=new URLSearchParams(location.search).get("case")||"desktop";
window.fixtureReportReads=[];
function Host(){
 const [name,setName]=useState(initial),scope=config[name];
 const getJson=useCallback(async(url,headers)=>{const r=await fetch(url,{headers,credentials:"include"});if(!r.ok)throw Error("fixture_http_"+r.status);const data=await r.json();if(url.endsWith("/funnel-metrics"))window.fixtureReportReads.push(data.first_party_attribution.money.find(row=>row.offering_id==="product-one")?.net_recorded_minor);return data;},[]);
 const postJson=useCallback(async()=>{throw Error("read_only_browser_proof");},[]);
 return <main><button onClick={()=>setName(name==="desktop"?"mobile":"desktop")}>Сменить тестовый бизнес</button><CommercialSalesWorkspace apiBase={location.origin} apiKey={scope.key} tenantId={scope.tenant_id} businessId={scope.business_id} getJson={getJson} postJson={postJson}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
