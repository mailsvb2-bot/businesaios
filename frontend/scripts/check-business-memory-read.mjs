import assert from "node:assert/strict";
import { readBusinessMemory } from "../src/businessIntelligenceRead.js";

const ownerScope = { tenant_id: "tenant-1", business_id: "biz-1" };
const calls = [];
const read = summary => readBusinessMemory({
  ownerScope,
  readSummary: async body => { calls.push(body); return summary; },
  readLegacyRecent: async body => { calls.push(body); return { runs: [{ run_id: "old" }] }; }
});
assert.deepEqual((await read({ ...ownerScope, recent_runs: [{ run_id: "new" }] })).recentRuns, [{ run_id: "new" }]);
assert.deepEqual(calls, [{ ...ownerScope, recent_runs_limit: 5 }]);
calls.length = 0;
assert.deepEqual((await read({ ...ownerScope, recent_runs: [] })).recentRuns, []);
assert.equal(calls.length, 1);
calls.length = 0;
assert.deepEqual((await read({ ...ownerScope })).recentRuns, [{ run_id: "old" }]);
assert.deepEqual(calls, [{ ...ownerScope, recent_runs_limit: 5 }, { ...ownerScope, limit: 5 }]);
calls.length = 0;
assert.equal((await read({ ...ownerScope, recent_runs: null })).recentUnavailable, true);
assert.equal(calls.length, 1);
calls.length = 0;
await assert.rejects(() => read({ ...ownerScope, business_id: "foreign", recent_runs: [] }), /scope_mismatch/);
assert.equal(calls.length, 1);
await assert.rejects(() => readBusinessMemory({
  ownerScope, readSummary: async () => { throw new Error("forbidden"); },
  readLegacyRecent: async () => assert.fail("denial must not fallback")
}), /forbidden/);
const partial = await readBusinessMemory({
  ownerScope, readSummary: async () => ownerScope,
  readLegacyRecent: async () => { throw new Error("unavailable"); }
});
assert.equal(partial.recentUnavailable, true);
assert.deepEqual(partial.memory, ownerScope);
console.log("business memory read: 8 scenarios passed");
