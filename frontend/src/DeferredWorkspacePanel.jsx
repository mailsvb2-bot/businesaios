import { useEffect, useMemo, useRef, useState } from "react";

// React keys contain only an ephemeral integer, never the credential or the
// owner identity used to drive the caller’s existing generation fence.
export function useDeferredWorkspaceGeneration(scopeIdentity) {
  const sequence = useRef(0);
  return useMemo(() => ++sequence.current, [scopeIdentity]);
}

// A route selection is already an explicit user intent. On the legacy long
// page each independent owner surface instead has a native, visible disclosure.
// Once activated, keep the same mounted owner to preserve drafts and pending
// idempotency/recovery state; the caller keys this panel by the exact workspace
// and session, so no state or in-flight readback survives an owner switch.
export function DeferredWorkspacePanel({ label, routed = false, routeSelected = false, children }) {
  const [visited, setVisited] = useState(routed && routeSelected);
  useEffect(() => { if (routed && routeSelected) setVisited(true); }, [routed, routeSelected]);
  if (routed) return visited || routeSelected ? children : null;
  return <details className="panel owner-workspace-disclosure" onToggle={(event) => {
    if (event.currentTarget.open) setVisited(true);
  }}>
    <summary>{label}</summary>
    {visited ? children : null}
  </details>;
}
