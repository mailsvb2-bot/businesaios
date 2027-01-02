import {useState} from "react";
import {createRoot} from "react-dom/client";
import {CommercialSalesWorkspace} from "../../frontend/src/CommercialSalesWorkspace.jsx";
const config=await fetch("/__fixture__/scope").then(r=>r.json());
const testCase=new URLSearchParams(location.search).get("case")||"desktop";
async function getJson(url,headers){
 const response=await fetch(url,{headers,credentials:"include"});
 if(!response.ok)throw Error("HTTP "+response.status);
 return response.json();
}
async function postJson(url,body,headers){
 const response=await fetch(url,{method:"POST",headers:{...headers,"Content-Type":"application/json"},body:JSON.stringify(body)});
 if(!response.ok)throw Error("HTTP "+response.status);
 return response.json();
}
function Host(){
 const [name,setName]=useState(testCase),scope=config[name];
 return <main><button type="button" onClick={()=>setName(name==="foreign"?testCase:"foreign")}>Сменить тестовый бизнес</button><CommercialSalesWorkspace apiBase={location.origin} apiKey={scope.key} tenantId={scope.tenant_id} businessId={scope.business_id} getJson={getJson} postJson={postJson}/></main>;
}
createRoot(document.getElementById("root")).render(<Host/>);
