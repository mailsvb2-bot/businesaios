import { useEffect, useId, useMemo, useRef, useState } from "react";

// React keys contain only an ephemeral integer, never the credential or the
// owner identity used to drive the caller’s existing generation fence.
export function useDeferredWorkspaceGeneration(scopeIdentity) {
  const sequence = useRef(0);
  return useMemo(() => ++sequence.current, [scopeIdentity]);
}

// A real button owns the reveal and first admission in one React transition.
// A native summary's asynchronous toggle can fail to arrive (or be coalesced)
// while the long owner page is settling. No paint/layout or native toggle
// event is now required before the requested owner is mounted. A closed,
// previously visited surface stays mounted to preserve pending operations.
export function DeferredOwnerDisclosure({ label, className, children }) {
  const contentId = useId();
  const [phase, setPhase] = useState("unvisited");
  const open = phase === "open";
  return <div className={className}>
    <button className="owner-disclosure-trigger" type="button" aria-expanded={open} aria-controls={contentId}
      onClick={() => setPhase(previous => previous === "open" ? "closed" : "open")}>
      <span className="owner-disclosure-chevron" aria-hidden="true" />{label}
    </button>
    <div id={contentId} hidden={!open}>{phase !== "unvisited" ? children : null}</div>
  </div>;
}

// A route selection is already an explicit user intent. On the legacy long
// page each independent owner surface instead has an explicit, visible disclosure.
// Once activated, keep the same mounted owner to preserve drafts and pending
// idempotency/recovery state; the caller keys this panel by the exact workspace
// and session, so no state or in-flight readback survives an owner switch.
export function DeferredWorkspacePanel({ label, routed = false, routeSelected = false, children }) {
  const [visited, setVisited] = useState(routed && routeSelected);
  useEffect(() => { if (routed && routeSelected) setVisited(true); }, [routed, routeSelected]);
  if (routed) return visited || routeSelected ? children : null;
  return <DeferredOwnerDisclosure className="panel owner-workspace-disclosure" label={label}>{children}</DeferredOwnerDisclosure>;
}
