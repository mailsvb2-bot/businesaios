import assert from "node:assert/strict";
import {classifyCostAttempt} from "../src/orderCostRecovery.js";
const receipt={expense_id:"private-test",currency:"RUB",amount:"10",category:"marketing"};
const attempt={tenantId:"t",businessId:"b",orderId:"o",actor:"u",anchor:"anchor",key:"k",expectedStatementId:"previous",initialCurrent:true,verified:true,eligible:true,availableRefs:[receipt]};
const original={tenant_id:"t",business_id:"b",chain:{conversion:"o"},verified:true,current_payment_eligible:true,owner_cost_statement:{action:{actor_id:"u"},anchor:"anchor",statement_id:"previous",statement_decision_id:"api-command:t:old",current:true,available_expenses:[receipt]}};
const classify=(patch={},outer={})=>classifyCostAttempt(attempt,{...original,...outer,owner_cost_statement:{...original.owner_cost_statement,...patch}});
assert.equal(classify(),"retry");
assert.equal(classify({statement_id:"new",statement_decision_id:"api-command:t:k"}),"confirmed");
for(const patch of [{statement_id:"new",statement_decision_id:"api-command:t:other"},{statement_decision_id:"api-command:t:k",current:false},{anchor:null},{action:{actor_id:"other"}},{current:false},{available_expenses:[]},{available_expenses:[{...receipt,amount:"11"}]}])assert.equal(classify(patch),"conflict");
for(const outer of [{tenant_id:"other"},{business_id:"other"},{chain:{conversion:"other"}},{verified:false},{current_payment_eligible:false}])assert.equal(classify({},outer),"conflict");
assert.equal(classifyCostAttempt(attempt,null),"conflict");
// Exact selected-ID readback is independent of the visible catalog page.
assert.equal(classify({available_expenses:[],expense_selection:[receipt]}),"retry");
for(const selection of [[],null,[{...receipt,amount:"11"}],[receipt,receipt],[receipt,{...receipt,expense_id:"extra"}]])assert.equal(classify({expense_selection:selection}),"conflict");
assert.equal(classify({available_expenses:[],expense_selection:undefined}),"conflict");
console.log("ORDER_COST_RECOVERY_CONTRACT_OK exact_tail_readback_and_fail_closed");
