import {createRoot} from "react-dom/client";
import {ProgramPublicationWorkspace} from "../../frontend/src/ProgramPublicationWorkspace.jsx";

async function getJson(url, headers) {
  const response = await fetch(url, {headers});
  if (!response.ok) throw Error(`HTTP ${response.status}`);
  return response.json();
}
async function postJson(url, body, headers) {
  const response = await fetch(url, {method: "POST", headers: {...headers, "Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (!response.ok) throw Error(`HTTP ${response.status}`);
  return response.json();
}
const config = await getJson("/__fixture__/scope");
const customerRead = await getJson("/business-workspace/customers", {"X-API-Key": config.key});
if (customerRead.tenant_id !== config.tenant_id || customerRead.business_id !== config.business_id || !Array.isArray(customerRead.customers)) throw Error("unconfirmed customer list");
createRoot(document.getElementById("root")).render(
  <ProgramPublicationWorkspace apiBase="" apiKey={config.key} tenantId={config.tenant_id}
    businessId={config.business_id} getJson={getJson} postJson={postJson} customers={customerRead.customers} customerListStatus="ready" />
);
