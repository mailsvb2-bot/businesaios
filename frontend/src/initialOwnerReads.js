// Share only concurrent initial reads of the same workspace and owner key.
// This is not a cache: a settled read is discarded. User refreshes and
// post-mutation readback always use the original getJson directly.
export function createInitialOwnerRead(getJson, ownerKey) {
  const pending = new Map();
  return (url, headers) => {
    if (!ownerKey || !headers || Object.keys(headers).length !== 1 || headers["X-API-Key"] !== ownerKey) {
      return getJson(url, headers);
    }
    if (pending.has(url)) return pending.get(url);
    const request = Promise.resolve().then(() => getJson(url, headers));
    pending.set(url, request);
    const forget = () => { if (pending.get(url) === request) pending.delete(url); };
    request.then(forget, forget);
    return request;
  };
}

// After catalog scope is known, independent authenticated read results may
// arrive in any order. Keep the existing loading boundary until every read
// settles, and preserve the original error signal for a rejected required
// read. No operation here writes or starts provider activity.
export async function settleOwnerBootstrapReads(reads) {
  const results = await Promise.allSettled(reads);
  const failure = results.find((result) => result.status === "rejected");
  if (failure) throw failure.reason;
}

// Publication ownership is distinct from transport coalescing. A newer
// explicit read of a resource supersedes its older bootstrap response.
export function createOwnerReadGeneration(scopeCurrent) {
  const generations = new Map();
  return (resource, stillActive = () => true) => {
    const generation = (generations.get(resource) || 0) + 1;
    generations.set(resource, generation);
    return () => scopeCurrent() && stillActive() && generations.get(resource) === generation;
  };
}

export function responseMatchesOwnerScope(payload, tenantId, businessId, requireDeclared = true) {
  if (!payload || typeof payload !== "object") return false;
  const matches = (key, expected) => Object.hasOwn(payload, key) ? payload[key] === expected : !requireDeclared;
  return matches("tenant_id", tenantId) && matches("business_id", businessId);
}

// Negative availability is useful only for the authenticated catalog's own
// bootstrap. Older/malformed responses and explicit refreshes keep the read.
export function shouldReadOptionalOwnerView(catalogRead, ownerScope, feature, initial) {
  return !initial || catalogRead?.scope !== ownerScope || catalogRead.availability?.[feature] !== false;
}
