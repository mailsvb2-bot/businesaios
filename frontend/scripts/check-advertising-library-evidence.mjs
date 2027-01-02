import assert from "node:assert/strict";
import {confirmedAdvertisingLibrary} from "../src/advertisingLibraryEvidence.js";
const scope=["tenant","business"],valid={tenant_id:scope[0],business_id:scope[1],spend_authorized:false,apply_requires_review:true,
 visuals:[{creative_key:"fixture",title_key:"Title"}],trials:[{trial_id:"trial",status:"ready"}],
 owned_images:[{receipt_id:"receipt",title:"Image",status:"succeeded"}]};
assert.equal(confirmedAdvertisingLibrary(valid,...scope),valid);
for(const patch of [{tenant_id:"another"},{business_id:"another"},{spend_authorized:true},{apply_requires_review:false},
 {owned_images:null},{owned_images:[{receipt_id:"bad/path",title:"Image",status:"succeeded"}]},
 {owned_images:[{receipt_id:"receipt",title:"Image",status:"running"}]},{owned_images:[valid.owned_images[0],valid.owned_images[0]]},
 {trials:[{trial_id:null,status:"ready"}]},{visuals:[null]}])
 assert.equal(confirmedAdvertisingLibrary({...valid,...patch},...scope),null,JSON.stringify(patch));
console.log("ADVERTISING_LIBRARY_READBACK_CONTRACT_OK");
