import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {BusinessSettingsWorkspace} from '../../frontend/src/BusinessSettingsWorkspace.jsx';
const config=await fetch('/__fixture__/scope').then(r=>r.json());
async function getJson(url,headers){const r=await fetch(url,{headers});if(!r.ok)throw Error(`HTTP ${r.status}`);return r.json();}
async function postJson(){throw Error('Read-only test fixture');}
function Host(){const [bid,setBid]=useState('studio');return <main>
 <button onClick={()=>setBid(b=>b==='studio'?'service':'studio')}>Сменить тестовый бизнес</button>
 <BusinessSettingsWorkspace key={bid} tenantId="settings-proof-tenant" businessId={bid} apiBase='' apiKey={config[bid]['x-api-key']} getJson={getJson} postJson={postJson}/></main>;}
createRoot(document.getElementById('root')).render(<Host/>);
