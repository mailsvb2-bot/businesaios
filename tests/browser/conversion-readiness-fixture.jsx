import {useState} from "react";
import {createRoot} from "react-dom/client";
import {CommercialSalesWorkspace} from "../../frontend/src/CommercialSalesWorkspace.jsx";

// A test-only host for the real workspace component and actual authenticated API.
const config = await fetch('/__fixture__/scope').then(response => response.json());
async function getJson(url, headers) {
  const response = await fetch(url, {headers});
  if (!response.ok) throw Error(`HTTP ${response.status}`);
  return response.json();
}
async function postJson(url, body, headers) {
  const response = await fetch(url, {method:"POST", headers:{...headers,"Content-Type":"application/json"}, body:JSON.stringify(body)});
  if (!response.ok) throw Error(`HTTP ${response.status}`);
  return response.json();
}
function Host() {
  const [scope,setScope] = useState(config.owner);
  return <main><button type="button" onClick={()=>setScope(current=>current.business_id===config.owner.business_id?config.other:config.owner)}>Сменить тестовый бизнес</button>
    <CommercialSalesWorkspace apiBase="" apiKey={scope.key} tenantId={scope.tenant_id} businessId={scope.business_id} getJson={getJson} postJson={postJson} />
  </main>;
}
createRoot(document.getElementById('root')).render(<Host/>);
