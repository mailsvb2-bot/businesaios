import {useState} from "react";
import {createRoot} from "react-dom/client";
import {PublicationCalendarWorkspace} from "../../frontend/src/PublicationCalendarWorkspace.jsx";
const config = await fetch('/__fixture__/scope').then(response => response.json());
async function request(url,headers,body){
  const response=await fetch(url,{headers:{...headers,...(body===undefined?{}:{'Content-Type':'application/json'})},...(body===undefined?{}:{method:'POST',body:JSON.stringify(body)})});
  if(!response.ok)throw Object.assign(Error(`HTTP ${response.status}`),{httpStatus:response.status});
  return response.json();
}
function Host(){
 const [scope,setScope]=useState(config.owner);
 return <main><button type="button" onClick={()=>setScope(current=>current.business_id===config.owner.business_id?config.other:config.owner)}>Сменить тестовый бизнес</button><button type="button" onClick={()=>setScope({...config.other,key:scope.key})}>Сменить бизнес с исходным ключом</button><PublicationCalendarWorkspace baseApi="" apiKey={scope.key} tenantId={scope.tenant_id} businessId={scope.business_id} getJson={request} postJson={(url,body,headers)=>request(url,headers,body)}/></main>;
}
createRoot(document.getElementById('root')).render(<Host/>);
