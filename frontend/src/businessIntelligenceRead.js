// The summary opt-in projects both views from one canonical memory snapshot.
// The old endpoint is used only when an authenticated, scoped legacy response
// omits the opt-in field, never after denial, malformed data or timeout.
export async function readBusinessMemory({ ownerScope, readSummary, readLegacyRecent }) {
  const summary = await readSummary({ ...ownerScope, recent_runs_limit: 5 });
  if (summary?.tenant_id !== ownerScope.tenant_id || summary?.business_id !== ownerScope.business_id) {
    throw new Error("business_memory_scope_mismatch");
  }
  if (Object.hasOwn(summary, "recent_runs")) {
    if (!Array.isArray(summary.recent_runs) || summary.recent_runs.length > 5) {
      return { memory: summary, recentRuns: [], recentUnavailable: true };
    }
    return { memory: summary, recentRuns: summary.recent_runs, recentUnavailable: false };
  }
  try {
    const legacy = await readLegacyRecent({ ...ownerScope, limit: 5 });
    if (!Array.isArray(legacy?.runs) || legacy.runs.length > 5) throw new Error("recent_runs_invalid");
    return { memory: summary, recentRuns: legacy.runs, recentUnavailable: false };
  } catch {
    return { memory: summary, recentRuns: [], recentUnavailable: true };
  }
}
