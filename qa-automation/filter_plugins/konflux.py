"""Filters that make the E2E waits robust to concurrent Konflux activity.

Under load, a tenant can have several PipelineRuns or Snapshots for the same
component: duplicate merge-request events cancel one another, earlier runs are
pruned, and new runs start late. Picking "the newest object" once and polling
it by name then waits on something cancelled or deleted. These filters let a
wait loop re-list objects on every attempt and judge the right one.
"""

CANCELLED_REASONS = {
    "Cancelled",
    "CancelledRunFinally",
    "StoppedRunFinally",
    "PipelineRunCancelled",
}


def _succeeded_condition(obj):
    for cond in ((obj or {}).get("status") or {}).get("conditions") or []:
        if cond.get("type") == "Succeeded":
            return cond
    return None


def konflux_run_state(run):
    """Return 'missing', 'running', 'succeeded', 'failed' or 'cancelled'."""
    if not run:
        return "missing"
    spec_status = str((run.get("spec") or {}).get("status") or "")
    cond = _succeeded_condition(run)
    if spec_status.startswith(("Cancelled", "Stopped")):
        return "cancelled"
    if not cond or cond.get("status") == "Unknown":
        return "running"
    if cond.get("status") == "True":
        return "succeeded"
    if cond.get("reason") in CANCELLED_REASONS:
        return "cancelled"
    return "failed"


def konflux_run_message(run):
    cond = _succeeded_condition(run) or {}
    name = ((run or {}).get("metadata") or {}).get("name", "<none>")
    return f"{name}: {cond.get('reason', 'NoCondition')} - {cond.get('message', '')}".strip()


def _newest(items):
    return sorted(items, key=lambda o: (o.get("metadata") or {}).get("creationTimestamp", ""))


def konflux_pick_run(resources, state=None):
    """Newest run that is not cancelled (or newest in the given state)."""
    runs = _newest(resources or [])
    if state:
        runs = [r for r in runs if konflux_run_state(r) == state]
    else:
        runs = [r for r in runs if konflux_run_state(r) != "cancelled"]
    return runs[-1] if runs else None


def konflux_only_cancelled(resources):
    """True when runs exist but every one of them was cancelled."""
    runs = resources or []
    return bool(runs) and all(konflux_run_state(r) == "cancelled" for r in runs)


def _condition(obj, ctype):
    for cond in ((obj or {}).get("status") or {}).get("conditions") or []:
        if cond.get("type") == ctype:
            return cond
    return {}


def konflux_snapshot_state(snapshot):
    """Return 'missing', 'running', 'passed', 'failed' or 'canceled'."""
    if not snapshot:
        return "missing"
    integration = _condition(snapshot, "AppStudioIntegrationStatus")
    tests = _condition(snapshot, "AppStudioTestSucceeded")
    if integration.get("reason") in ("Canceled", "Cancelled"):
        return "canceled"
    if integration.get("status") == "True" and integration.get("reason") == "Finished":
        if tests.get("status") == "True":
            return "passed"
        if tests.get("status") == "False":
            return "failed"
    if integration.get("status") == "False" and integration.get("reason") not in (None, "", "InProgress"):
        return "failed"
    return "running"


def konflux_pick_snapshot(resources, image_digest=None, state=None, event_type=None):
    """Newest non-canceled Snapshot, optionally filtered by image digest,
    integration state, and PaC event type ('push' or 'Merge_Request')."""
    snaps = _newest(resources or [])
    if event_type:
        snaps = [s for s in snaps
                 if ((s.get("metadata") or {}).get("labels") or {}).get(
                     "pac.test.appstudio.openshift.io/event-type") == event_type]
    if image_digest:
        snaps = [s for s in snaps
                 if any(image_digest in str(c.get("containerImage", ""))
                        for c in (s.get("spec") or {}).get("components") or [])]
    if state:
        snaps = [s for s in snaps if konflux_snapshot_state(s) == state]
    else:
        snaps = [s for s in snaps if konflux_snapshot_state(s) != "canceled"]
    return snaps[-1] if snaps else None


def konflux_slsa_provenance(attestations):
    """Decoded payload of the newest-listed SLSA provenance attestation, or None.

    cosign returns attestations in no guaranteed order; an SPDX SBOM can come
    first, so never assume index 0 is provenance.
    """
    import base64
    import json

    found = None
    for att in attestations or []:
        payload = (att or {}).get("payload")
        if not payload:
            continue
        try:
            doc = json.loads(base64.b64decode(payload))
        except (ValueError, TypeError):
            continue
        if "slsa.dev/provenance" in str(doc.get("predicateType", "")):
            found = doc
    return found


class FilterModule:
    def filters(self):
        return {
            "konflux_run_state": konflux_run_state,
            "konflux_run_message": konflux_run_message,
            "konflux_pick_run": konflux_pick_run,
            "konflux_only_cancelled": konflux_only_cancelled,
            "konflux_snapshot_state": konflux_snapshot_state,
            "konflux_pick_snapshot": konflux_pick_snapshot,
            "konflux_slsa_provenance": konflux_slsa_provenance,
        }
