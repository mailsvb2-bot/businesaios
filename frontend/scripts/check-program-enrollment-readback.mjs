import assert from "node:assert/strict";
import {validProgramEnrollment,validProgramEnrollmentList} from "../src/programEnrollmentReadback.js";

const program={tenant_id:"t",business_id:"b",id:"p",lessons:[{position:1},{position:2}]};
const receipt={tenant_id:"t",business_id:"b",program_id:"p",id:"e",customer_id:"c",
  enrolled_at_ms:1,status:"awaiting_delivery",progress:[{position:1,status:"pending"},{position:2,status:"pending"}]};
assert.equal(validProgramEnrollment(receipt,program,"c"),true);
assert.equal(validProgramEnrollmentList([receipt],program),true);
assert.equal(validProgramEnrollmentList([receipt,{...receipt,id:"other",customer_id:"new"}],program),true);
for(const patch of [{tenant_id:"alien"},{business_id:"alien"},{program_id:"other"},{customer_id:"other"},
  {enrolled_at_ms:0},{status:"completed"},{progress:[{position:1,status:"delivered"},{position:2,status:"pending"}]},
  {progress:[{position:2,status:"pending"},{position:1,status:"pending"}]}]){
  assert.equal(validProgramEnrollment({...receipt,...patch},program,"c"),false);
}
assert.equal(validProgramEnrollmentList([receipt,{...receipt,id:"other"}],program),false);
assert.equal(validProgramEnrollmentList([receipt,{...receipt,customer_id:"other"}],program),false);
assert.equal(validProgramEnrollmentList([receipt,{...receipt,customer_id:"other",id:"other",tenant_id:"alien"}],program),false);
assert.equal(validProgramEnrollmentList([],program),true);
console.log("PROGRAM_ENROLLMENT_READBACK_VALIDATION_OK");
