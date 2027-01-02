import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {BusinessSettingsWorkspace} from '../../frontend/src/BusinessSettingsWorkspace.jsx';
const config=await fetch('/__fixture__/scope').then(r=>r.json());
async function call(url,headers,body){const r=await fetch(url,{headers:body?{...headers,'Content-Type':'application/json'}:headers,...(body?{method:'POST',body:JSON.stringify(body)}:{})});if(!r.ok)throw Object.assign(Error(`HTTP ${r.status}`),{httpStatus:r.status});return r.json();}
const getJson=(url,headers)=>call(url,headers);
const postJson=(url,body,headers)=>call(url,headers,body);
function Host(){const [bid,setBid]=useState('studio');return <main>
 <button onClick={()=>setBid(b=>b==='studio'?'service':'studio')}>Сменить тестовый бизнес</button>
 <BusinessSettingsWorkspace key={bid} tenantId={config.tenant_id} businessId={bid} apiBase='' apiKey={config.headers[bid]['x-api-key']} getJson={getJson} postJson={postJson}/></main>;}
createRoot(document.getElementById('root')).render(<Host/>);
