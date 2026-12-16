"""Pick the candidate to deliver and build the result from it alone.

A candidate is one revision: the scene, HTML, background, render and review that
were produced together. The result never mixes revisions - the HTML, the
background URL embedded in it, the preview, the text layers and the findings
all come from the selected record (docs/CONTRACTS.md, "selected candidate").

Ranking is on usability first, then on the kind of defect left: a background
with residual lettering is worse than a misplaced text box, because a user can
move a box in the editor but cannot remove baked text there.
"""

from __future__ import annotations

_WEIGHT = {"image": 100, "content": 40, "layout": 10, "technical": 10, "review": 1}


def usable(candidate):
    return bool(candidate and candidate.get("htmlKey") and candidate.get("backgroundUrl")
                and candidate.get("nativeKey"))


def score(candidate):
    """Lower is better. Reviewed candidates beat unreviewed ones."""
    blocking = [f for f in candidate.get("findings") or [] if f.get("severity") == "blocking"]
    penalty = sum(_WEIGHT.get(f.get("kind"), 10) for f in blocking)
    if not candidate.get("reviewKey"):
        penalty += 500
    # Later revisions win ties: each one is a correction of the one before.
    return (penalty, -int(candidate.get("revision") or 0))


def choose(candidates):
    pool = [c for c in (candidates or {}).values() if usable(c)]
    if not pool:
        return None, []
    ranked = sorted(pool, key=score)
    reasons = [
        {"revision": c["revision"], "score": score(c)[0],
         "blockingFindings": sum(1 for f in c.get("findings") or [] if f.get("severity") == "blocking")}
        for c in ranked
    ]
    return ranked[0], reasons


def warnings_for(candidate, stage_warnings):
    """The caller-facing warning list: stage warnings plus this candidate's findings."""
    out = list(stage_warnings or [])
    for f in candidate.get("findings") or []:
        out.append({
            "code": f["code"],
            "severity": f["severity"],
            "affectedElementIds": f.get("affectedElementIds") or [],
            "message": f["message"],
            "suggestedAction": _ACTIONS.get(f.get("kind")),
        })
    if not candidate.get("reviewKey"):
        out.append({
            "code": "VISUAL_REVIEW_MISSING", "severity": "blocking", "affectedElementIds": [],
            "message": "This candidate was not visually reviewed; its fidelity is unverified.",
            "suggestedAction": "Compare the result with the original before use.",
        })
    return out


_ACTIONS = {
    "image": "Inspect the background with the text hidden; remaining lettering cannot be edited.",
    "content": "Proofread the text against the original image and correct it in the editor.",
    "layout": "Adjust the position or size of the text box in the editor.",
    "technical": "Check the layer in the editor.",
    "review": "Check this block manually.",
}


def outcome(warnings, stop_reason, selected_revision):
    blocking = any(w.get("severity") == "blocking" for w in warnings)
    review_needed = blocking or any(w.get("severity") == "warning" for w in warnings)
    return {
        "qualityPassed": not blocking,
        "needsReview": review_needed,
        "publishReady": not review_needed and stop_reason == "APPROVED",
        "selectedRevision": selected_revision,
        "stopReason": stop_reason,
    }
