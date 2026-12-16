"""Visual review of one candidate and the bounded repair decision.

The vision model compares the ORIGINAL image, the cleaned background and the
rendered HTML, and reports facts in strict JSON. The decision is made here, in
code, from those facts plus the renderer's own DOM measurements:

  residual lettering / damaged artwork      -> one image-cleaning correction
  misplaced, mis-sized or overflowing text  -> up to two HTML/CSS rounds
  anything else, or budgets used up         -> finalize (with warnings)

A typography or position finding never triggers image generation.
"""

from __future__ import annotations

_BOX = {
    "x": {"type": "integer"},
    "y": {"type": "integer"},
    "width": {"type": "integer"},
    "height": {"type": "integer"},
}

REVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["blocks", "missingText", "residualLettering", "artworkDamage",
                 "duplicatedBackgrounds", "hebrewOk", "ltrRunsOk", "summary"],
    "properties": {
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "present", "textMatches", "displayOk", "positionOk",
                             "dx", "dy", "widthScale", "fontScale", "lineBreaksOk", "note"],
                "properties": {
                    "id": {"type": "string"},
                    "present": {"type": "boolean"},
                    "textMatches": {"type": "boolean"},
                    "displayOk": {"type": "boolean"},
                    "positionOk": {"type": "boolean"},
                    "dx": {"type": "integer"},
                    "dy": {"type": "integer"},
                    "widthScale": {"type": "number"},
                    "fontScale": {"type": "number"},
                    "lineBreaksOk": {"type": "boolean"},
                    "note": {"type": "string"},
                },
            },
        },
        "missingText": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["text", *_BOX],
                      "properties": {"text": {"type": "string"}, **_BOX}},
        },
        "residualLettering": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["text", *_BOX],
                      "properties": {"text": {"type": "string"}, **_BOX}},
        },
        "artworkDamage": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["description", *_BOX],
                      "properties": {"description": {"type": "string"}, **_BOX}},
        },
        "duplicatedBackgrounds": {"type": "array", "items": {"type": "string"}},
        "hebrewOk": {"type": "boolean"},
        "ltrRunsOk": {"type": "boolean"},
        "summary": {"type": "string"},
    },
}

#: Bounds on what one HTML round may move a block. A review asking for more is
#: describing a transcription problem, not a nudge, and is not applied blindly.
MAX_SHIFT_FRACTION = 0.08
SCALE_RANGE = (0.8, 1.25)


def _finding(code, message, affected=(), severity="blocking", kind="layout", region=None):
    return {"code": code, "severity": severity, "kind": kind,
            "affectedElementIds": list(affected), "message": message, "region": region}


def findings(verdict, render_checks, region_changes, blocks, element_ids, no_change_level):
    """Merge the model verdict and the measured checks into one finding list.

    `element_ids` maps scene layer id -> HTML element id, so renderer problems
    (which name elements) are reported against the same ids as the blocks.
    """
    out = []
    by_element = {v: k for k, v in element_ids.items()}
    known = {b["id"] for b in blocks}
    reviewed = {b.get("id") for b in verdict.get("blocks", [])}

    for b in verdict.get("blocks", []):
        if b.get("id") not in known:
            continue
        if not b.get("present"):
            out.append(_finding("TEXT_NOT_RENDERED", f"{b['id']}: {b.get('note') or 'not visible in the render'}",
                                [b["id"]], kind="layout"))
        if not b.get("textMatches"):
            out.append(_finding("TRANSCRIPTION_MISMATCH",
                                f"{b['id']} does not match the source wording: {b.get('note', '')}",
                                [b["id"]], kind="content"))
        if not b.get("displayOk"):
            out.append(_finding("TEXT_DISPLAY_WRONG",
                                f"{b['id']} displays incorrectly (direction, order or glyphs): {b.get('note', '')}",
                                [b["id"]], kind="content"))
        if not b.get("positionOk") or not b.get("lineBreaksOk"):
            out.append(_finding("TEXT_PLACEMENT", f"{b['id']}: {b.get('note') or 'position or line breaks differ'}",
                                [b["id"]], kind="layout"))
    for missing_id in sorted(known - reviewed):
        out.append(_finding("REVIEW_INCOMPLETE", f"The review did not assess {missing_id}.",
                            [missing_id], severity="warning", kind="review"))

    for item in verdict.get("missingText", []):
        out.append(_finding("TEXT_NOT_EXTRACTED",
                            f"Source text {item.get('text')!r} has no editable layer.",
                            kind="content", region=_region(item)))
    for item in verdict.get("residualLettering", []):
        out.append(_finding("RESIDUAL_TEXT",
                            f"The background still shows lettering {item.get('text')!r}.",
                            kind="image", region=_region(item)))
    for item in verdict.get("artworkDamage", []):
        out.append(_finding("ARTWORK_CHANGED",
                            f"Text removal changed the artwork: {item.get('description')}",
                            kind="image", region=_region(item)))
    for item in verdict.get("duplicatedBackgrounds", []):
        out.append(_finding("TEXT_BACKGROUND_DUPLICATED", str(item), kind="image"))
    if not verdict.get("hebrewOk", True):
        out.append(_finding("RTL_DISPLAY_WRONG", "Right-to-left text does not display correctly.",
                            kind="content"))
    if not verdict.get("ltrRunsOk", True):
        out.append(_finding("LTR_RUN_WRONG", "A phone number, URL or Latin run displays in the wrong order.",
                            kind="content"))

    for problem in (render_checks or {}).get("problems", []):
        layer = by_element.get(problem.get("layerId"), problem.get("layerId"))
        code = problem.get("code")
        if code in ("TEXT_OVERFLOW", "OUT_OF_BOUNDS"):
            out.append(_finding(f"RENDER_{code}", problem.get("message", code), [layer] if layer else [],
                                kind="layout"))
        elif code:
            out.append(_finding(f"RENDER_{code}", problem.get("message", code), [layer] if layer else [],
                                kind="technical"))

    # Measured, and only ever evidence of failure: an untouched text region.
    for block_id, change in (region_changes or {}).items():
        if change < no_change_level:
            out.append(_finding("RESIDUAL_TEXT",
                                f"The pixels under {block_id} did not change; its lettering was not removed.",
                                [block_id], kind="image",
                                region=next((b["box"] for b in blocks if b["id"] == block_id), None)))
    return out


def _region(item):
    try:
        return {k: int(item[k]) for k in ("x", "y", "width", "height")}
    except (KeyError, TypeError, ValueError):
        return None


def decide(found, *, image_available, html_available):
    """`CLEAN`, `BUILD` or `FINALIZE`, with the reason."""
    blocking = [f for f in found if f["severity"] == "blocking"]
    if any(f["kind"] == "image" for f in blocking) and image_available:
        return "CLEAN", "image defects: one cleaning correction"
    if any(f["kind"] == "layout" for f in blocking) and html_available:
        return "BUILD", "layout defects: HTML/CSS correction"
    if not blocking:
        return "FINALIZE", "APPROVED"
    kinds = {f["kind"] for f in blocking}
    if ("image" in kinds and not image_available) or ("layout" in kinds and not html_available):
        return "FINALIZE", "CORRECTION_EXHAUSTED"
    # Content findings (a mis-transcription, missing text) are not repaired
    # automatically: the source wording is the authority and a person decides.
    return "FINALIZE", "NEEDS_HUMAN_REVIEW"


def patch_scene(scene, verdict, render_checks, element_ids, canvas):
    """Apply bounded, review-requested geometry/typography changes. Returns changes.

    Deterministic: the same verdict always produces the same scene. Only text
    layers move; the background image is never touched by an HTML round.
    """
    by_id = {layer["id"]: layer for layer in scene["textLayers"]}
    by_element = {v: k for k, v in element_ids.items()}
    changes = []
    max_dx = round(canvas["width"] * MAX_SHIFT_FRACTION)
    max_dy = round(canvas["height"] * MAX_SHIFT_FRACTION)

    for b in verdict.get("blocks", []):
        layer = by_id.get(b.get("id"))
        if layer is None or (b.get("positionOk") and b.get("lineBreaksOk")):
            continue
        before = {k: layer[k] for k in ("x", "y", "width", "height", "fontSize")}
        dx = max(-max_dx, min(max_dx, int(b.get("dx") or 0)))
        dy = max(-max_dy, min(max_dy, int(b.get("dy") or 0)))
        ws = max(SCALE_RANGE[0], min(SCALE_RANGE[1], float(b.get("widthScale") or 1.0)))
        fs = max(SCALE_RANGE[0], min(SCALE_RANGE[1], float(b.get("fontScale") or 1.0)))
        width = max(8, round(layer["width"] * ws))
        if layer["align"] == "right":
            x = layer["x"] + layer["width"] - width + dx
        elif layer["align"] == "center":
            x = layer["x"] + (layer["width"] - width) // 2 + dx
        else:
            x = layer["x"] + dx
        layer["x"] = max(0, min(canvas["width"] - 8, x))
        layer["width"] = min(width, canvas["width"] - layer["x"])
        layer["y"] = max(0, min(canvas["height"] - 8, layer["y"] + dy))
        layer["fontSize"] = max(6, min(512, round(layer["fontSize"] * fs)))
        layer["height"] = min(layer["height"], canvas["height"] - layer["y"])
        after = {k: layer[k] for k in before}
        if after != before:
            changes.append({"id": layer["id"], "before": before, "after": after, "source": "review"})

    for problem in (render_checks or {}).get("problems", []):
        layer = by_id.get(by_element.get(problem.get("layerId")))
        if layer is None or problem.get("code") != "TEXT_OVERFLOW":
            continue
        measured = problem.get("measured") or {}
        before = {k: layer[k] for k in ("x", "y", "width", "height", "fontSize")}
        if measured.get("axis") == "height":
            layer["height"] = min(canvas["height"] - layer["y"], int(measured.get("content", layer["height"])) + 2)
        elif measured.get("axis") == "width":
            grow = int(measured.get("content", layer["width"])) + 2 - layer["width"]
            if layer["align"] == "right":
                layer["x"] = max(0, layer["x"] - grow)
            elif layer["align"] == "center":
                layer["x"] = max(0, layer["x"] - grow // 2)
            layer["width"] = min(canvas["width"] - layer["x"], layer["width"] + grow)
        after = {k: layer[k] for k in before}
        if after != before:
            changes.append({"id": layer["id"], "before": before, "after": after, "source": "render"})
    return changes
