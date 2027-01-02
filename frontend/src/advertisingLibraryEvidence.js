// Canonical read-only owner projection. Unknown or differently scoped
// responses must never be treated as an empty or usable current library.
const text = value=>typeof value==="string"&&value.trim().length>0;
const unique = (rows,key)=>new Set(rows.map(row=>row[key])).size===rows.length;
export function confirmedAdvertisingLibrary(value,tenantId,businessId){
  if(!value||value.tenant_id!==tenantId||value.business_id!==businessId||
     value.spend_authorized!==false||value.apply_requires_review!==true||
     !Array.isArray(value.visuals)||!Array.isArray(value.trials)||!Array.isArray(value.owned_images)||
     value.visuals.some(row=>!row||!text(row.creative_key)||typeof row.title_key!=="string")||
     value.trials.some(row=>!row||!text(row.trial_id)||!text(row.status))||
     value.owned_images.some(row=>!row||!text(row.receipt_id)||row.receipt_id.length>200||
       /[/?#]/.test(row.receipt_id)||typeof row.title!=="string"||!["succeeded","delivered"].includes(row.status))||
     !unique(value.owned_images,"receipt_id")||!unique(value.trials,"trial_id"))return null;
  return value;
}
