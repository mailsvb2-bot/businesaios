import assert from 'node:assert/strict';
import { createInitialOwnerRead } from '../src/initialOwnerReads.js';
const requests=[];
const read=(url,headers)=>new Promise((resolve,reject)=>requests.push({url,headers,resolve,reject}));
const owner={"X-API-Key":"synthetic-owner"};
const shared=createInitialOwnerRead(read,owner['X-API-Key']);
const p=shared('/analytics',owner), q=shared('/analytics',{"X-API-Key":"synthetic-owner"});
assert.strictEqual(p,q); await Promise.resolve(); assert.equal(requests.length,1);
// An explicit refresh bypasses the initial-read helper even while a read is pending.
const fresh=read('/analytics',owner); assert.equal(requests.length,2); assert.notEqual(fresh,p);
requests[1].resolve({revision:2}); assert.deepEqual(await fresh,{revision:2});
requests[0].resolve({revision:1}); assert.deepEqual(await p,{revision:1}); assert.deepEqual(await q,{revision:1});
const next=shared('/analytics',owner); await Promise.resolve(); assert.equal(requests.length,3); assert.notEqual(next,p);
requests[2].reject(new Error('synthetic denied')); await assert.rejects(next,/synthetic denied/);
const retry=shared('/analytics',owner); await Promise.resolve(); assert.equal(requests.length,4);
const foreign=shared('/analytics',{"X-API-Key":"foreign"}); assert.equal(requests.length,5); assert.notEqual(foreign,retry);
const otherScope=createInitialOwnerRead(read,owner['X-API-Key']); const scopeRead=otherScope('/analytics',owner); await Promise.resolve(); assert.equal(requests.length,6); assert.notEqual(scopeRead,retry);
const augmented=shared('/analytics',{"X-API-Key":"synthetic-owner","X-Other":"scope"}); assert.equal(requests.length,7);assert.notEqual(augmented,retry);
for(let i=3;i<7;i++) requests[i].resolve(i);
assert.equal(await retry,3); assert.equal(await foreign,4); assert.equal(await scopeRead,5); assert.equal(await augmented,6);
console.log('PASS initial-only owner pending sharing, explicit fresh read, settlement/rejection cleanup, scope/extra headers isolation');

// A fast rejection must not remove the loading boundary while independent
// reads are still outstanding, and the original failure remains visible.
const { settleOwnerBootstrapReads } = await import('../src/initialOwnerReads.js');
let finishSlow, settled = false;
const slow = new Promise((resolve) => { finishSlow = resolve; });
const originalFailure = new Error('required owner read rejected');
const startup = settleOwnerBootstrapReads([Promise.reject(originalFailure), slow]);
startup.then(() => { settled = true; }, () => { settled = true; });
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(settled, false);
finishSlow('loaded');
await assert.rejects(startup, (reason) => reason === originalFailure);
assert.equal(settled, true);
await settleOwnerBootstrapReads([Promise.resolve('catalog history'), Promise.resolve('customers')]);
console.log('PASS independent authenticated reads complete before loading clears and preserve required-read errors');
const { createOwnerReadGeneration, responseMatchesOwnerScope } = await import('../src/initialOwnerReads.js');
let scopeCurrent = true, bootActive = true;
const begin = createOwnerReadGeneration(() => scopeCurrent);
const stale = begin('operations', () => bootActive);
const explicit = begin('operations');
const history = begin('history:telegram', () => bootActive);
assert.equal(stale(), false); assert.equal(explicit(), true); assert.equal(history(), true);
bootActive = false; assert.equal(history(), false); assert.equal(explicit(), true);
scopeCurrent = false; assert.equal(explicit(), false);
assert.equal(responseMatchesOwnerScope({tenant_id:'t', business_id:'b'}, 't', 'b'), true);
assert.equal(responseMatchesOwnerScope({tenant_id:'other', business_id:'b'}, 't', 'b'), false);
assert.equal(responseMatchesOwnerScope({tenant_id:'t', business_id:'other'}, 't', 'b'), false);
console.log('PASS superseded and owner-switched readbacks cannot publish state, foreign declared scope rejected');
assert.equal(responseMatchesOwnerScope({tenant_id:'t'}, 't', 'b'), false);
assert.equal(responseMatchesOwnerScope({tenant_id:null,business_id:'b'}, 't', 'b'), false);
assert.equal(responseMatchesOwnerScope({tenant_id:'t',business_id:''}, 't', 'b'), false);
assert.equal(responseMatchesOwnerScope({records:[]}, 't', 'b', false), true);
assert.equal(responseMatchesOwnerScope({tenant_id:null,records:[]}, 't', 'b', false), false);

const {shouldReadOptionalOwnerView}=await import('../src/initialOwnerReads.js');
const availability = {scope:'owner-a', availability:{sales_sources:false, communications:true}};
assert.equal(shouldReadOptionalOwnerView(availability,'owner-a','sales_sources',true),false);
assert.equal(shouldReadOptionalOwnerView(availability,'owner-a','communications',true),true);
assert.equal(shouldReadOptionalOwnerView(availability,'owner-a','sales_sources',false),true);
assert.equal(shouldReadOptionalOwnerView(availability,'owner-b','sales_sources',true),true);
for (const read of [null,{scope:'owner-a'},{scope:'owner-a',availability:{sales_sources:'false'}}]) {
  assert.equal(shouldReadOptionalOwnerView(read,'owner-a','sales_sources',true),true);
}
console.log('PASS optional bootstrap uses only current scoped explicit false; legacy, malformed, explicit refresh read');
