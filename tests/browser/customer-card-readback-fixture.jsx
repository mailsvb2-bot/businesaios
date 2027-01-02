import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Workspace} from '../../frontend/src/App.jsx';
const config=await fetch('/__fixture__/scope').then(r=>r.json());
function Host(){
 const [bid,setBid]=useState('owner');
 return <><button onClick={()=>setBid(b=>b==='owner'?'other':'owner')}>Сменить тестовый бизнес</button>
 <Workspace data={config[bid]} apiBase={location.origin} businesses={[]} onRestart={()=>{}} onRetryAccess={()=>{}} onSwitchBusiness={()=>{}}/></>;
}
createRoot(document.getElementById('root')).render(<Host/>);
