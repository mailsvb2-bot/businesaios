import {useMemo,useState} from "react";
import {createRoot} from "react-dom/client";
import {OwnerControlWorkspace} from "../../frontend/src/OwnerControlWorkspace.jsx";
const config = await fetch('/__fixture__/scope').then(response => response.json());
async function getJson(url,headers){const response=await fetch(url,{headers});if(!response.ok)throw Error(`HTTP ${response.status}`);return response.json();}
function Host(){
 const [scope,setScope]=useState(config.owner),[active,setActive]=useState(true);
 const headers=useMemo(()=>({"X-API-Key":scope.key}),[scope]);
 return <main><button type="button" onClick={()=>setScope(current=>current.business_id===config.owner.business_id?config.other:config.owner)}>Сменить тестовый бизнес</button><button type="button" onClick={()=>setActive(a=>!a)}>Переключить активность</button><OwnerControlWorkspace baseApi="" headers={headers} tenantId={scope.tenant_id} businessId={scope.business_id} active={active} getJson={getJson} postJson={()=>{throw Error("writes forbidden");}}/></main>;
}
createRoot(document.getElementById('root')).render(<Host/>);
