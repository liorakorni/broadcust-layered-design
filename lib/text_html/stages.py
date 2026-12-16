"""One function per workflow stage (workflow-text-html.asl.json).

Each stage reads the job record and its own job-scoped artifacts, does one bounded
piece of work, persists its output immutably BEFORE returning, and returns small
pointers plus `next` - the workflow's routing decision. Image bytes and HTML never
travel through workflow state.

  TEXT_INGEST      fetch + validate the source, store it and its oriented PNG
  TEXT_TRANSCRIBE  vision: every text block, structured -> validated scene
  TEXT_CLEAN       image edit with a mask over the lettering -> one background
  TEXT_BUILD       publish background, assemble HTML (existing builder), fit text
  TEXT_RENDER      Chromium render + DOM checks (existing renderer)
  TEXT_REVIEW      vision compare original / background / render -> decision
  TEXT_FINALIZE    select one coherent candidate, write the result
"""

from __future__ import annotations

import copy
import io
import json
import logging

import conf
from lib import artifacts, assemble_html, jobs, media, prompts, reference
from lib import render as renderer
from lib.errors import AssetInvalid, Code, LayeredDesignError, ReferenceFetchFailed, Stage
from lib.providers import vision
from lib.text_html import clean, layout, review, select, store
from lib.text_html import request as text_request

log = logging.getLogger("image-to-text-html.stages")

S = Stage


def _canvas(job):
    return {"width": int(job["canvasWidth"]), "height": int(job["canvasHeight"])}


def _fill(name, **data):
    """Render a prompt template, then insert data verbatim.

    prompts.render refuses unfilled `{placeholders}`; transcribed copy may itself
    contain braces, so data is substituted after that check, never through it.
    """
    text = prompts.render(name, **{k: f"\x00{k}\x00" for k in data})
    for key, value in data.items():
        text = text.replace(f"\x00{key}\x00", str(value))
    return text


def _put_png(job_id, stage, attempt, name, data):
    return artifacts.put_bytes(artifacts.artifact_key(job_id, stage, attempt, name), data, "image/png")


def _put_json(job_id, stage, attempt, name, obj):
    return artifacts.put_json(artifacts.artifact_key(job_id, stage, attempt, name), obj)


def _warnings(job):
    return list(job.get("warnings") or [])


# --------------------------------------------------------------------------
# TEXT_INGEST
# --------------------------------------------------------------------------


class SourceInvalid(LayeredDesignError):
    stage = S.TEXT_INGEST
    code = Code.INVALID_REQUEST
    category = "content"


def ingest(job_id):
    job = jobs.get_job_unscoped(job_id)
    jobs.set_stage(job_id, S.TEXT_INGEST)
    req = artifacts.get_json(job_id, job["requestKey"])

    try:
        text_request.check_source_url(req["imageUrl"])
        fetched = reference.fetch(req["imageUrl"], max_bytes=conf.TEXT_HTML_MAX_SOURCE_BYTES)
    except ValueError as exc:
        raise SourceInvalid(str(exc)) from exc
    except ReferenceFetchFailed as exc:
        raise ReferenceFetchFailed(exc.message, stage=S.TEXT_INGEST) from exc
    except AssetInvalid as exc:
        raise SourceInvalid(exc.message) from exc

    original, notes = decode_source(fetched["bytes"])
    canvas = {"width": original.width, "height": original.height}
    raw_key = artifacts.artifact_key(job_id, S.TEXT_INGEST, 1, "source.bin")
    stored_source = artifacts.put_bytes(raw_key, fetched["bytes"], fetched["mimeType"], overwrite=True)
    stored_png = artifacts.put_bytes(
        artifacts.artifact_key(job_id, S.TEXT_INGEST, 1, "original.png"),
        clean.png(original), "image/png", overwrite=True)

    warnings = text_request.instruction_warnings(req.get("instructions")) + notes
    pointers = {
        "source": stored_source["key"], "sourceSha256": stored_source["sha256"],
        "sourceMimeType": fetched["mimeType"],
        "original": stored_png["key"], "originalSha256": stored_png["sha256"],
    }
    jobs.record_artifacts(job_id, S.TEXT_INGEST, 1, pointers)
    store.set_fields(job_id, canvasWidth=canvas["width"], canvasHeight=canvas["height"],
                     warnings=warnings)
    return {**pointers, **canvas, "next": "TRANSCRIBE"}


def decode_source(data):
    """Decode, orient and bound the source. Returns `(rgb_image, warnings)`.

    The canvas is the source's ORIENTED size: EXIF rotation is applied, nothing is
    cropped, padded or resized.
    """
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = conf.TEXT_HTML_MAX_PIXELS * 2
    notes = []
    try:
        img = Image.open(io.BytesIO(data))
        fmt = img.format
        if fmt not in ("PNG", "JPEG", "WEBP"):
            raise SourceInvalid(f"Image format {fmt} is not supported; use PNG, JPEG or WebP.")
        if getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1:
            raise SourceInvalid("Animated images are not supported.")
        if img.width * img.height > conf.TEXT_HTML_MAX_PIXELS:
            raise SourceInvalid(f"The image exceeds {conf.TEXT_HTML_MAX_PIXELS} pixels.")
        img.load()
        img = ImageOps.exif_transpose(img)
    except SourceInvalid:
        raise
    except Exception as exc:  # noqa: BLE001 - a corrupt file, whatever the cause
        raise SourceInvalid("The supplied file is not a decodable image.") from exc

    w, h = img.size
    low, high = conf.TEXT_HTML_MIN_SIDE, conf.TEXT_HTML_MAX_SIDE
    if not (low <= w <= high and low <= h <= high):
        raise SourceInvalid(f"Image sides must be {low}..{high} px; this one is {w}x{h}.")
    if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        if rgba.getchannel("A").getextrema()[0] < 250:
            notes.append(layout._warning(
                "SOURCE_TRANSPARENCY_FLATTENED",
                "The source has transparent areas; they were flattened onto white for the background.",
                severity="info"))
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat, notes
    return img.convert("RGB"), notes


# --------------------------------------------------------------------------
# TEXT_TRANSCRIBE
# --------------------------------------------------------------------------


def transcribe(job_id):
    job = jobs.get_job_unscoped(job_id)
    jobs.set_stage(job_id, S.TEXT_TRANSCRIBE)
    attempt = store.next_counter(job, "transcribeAttempts")
    store.set_fields(job_id, transcribeAttempts=attempt)
    req = artifacts.get_json(job_id, job["requestKey"])
    canvas = _canvas(job)
    original = artifacts.get_bytes(job_id, job["artifacts"][S.TEXT_INGEST]["original"])
    extract_bg = bool(req.get("extractTextBackgrounds"))

    prompt = _fill(
        "text-html-transcribe",
        width=canvas["width"], height=canvas["height"],
        instructions=json.dumps(req.get("instructions") or "", ensure_ascii=False),
        logo_rule=("- If the caller's instructions explicitly ask to extract lettering from a logo, "
                   "sign or packaging, extract it only where it is plain flat type you can "
                   "transcribe with confidence; otherwise keep it and explain in notes."),
        background_rule=(
            "Text backgrounds WILL be rebuilt as editable shapes: measure simple panels precisely."
            if extract_bg else
            "Text backgrounds will stay in the image; still describe them."),
    )
    raw = vision.analyze(
        prompt, (original,), schema=layout.TRANSCRIPTION_SCHEMA,
        schema_name="text_transcription_v1", model=conf.SCENE_MODEL,
        operation_id=f"{job_id}:transcribe:{attempt}",
        detail="original",  # coordinates must be in the source frame
    )
    raw_stored = _put_json(job_id, S.TEXT_TRANSCRIBE, attempt, "transcription.json", raw)

    scene, blocks, warnings, preserved = layout.build_scene(
        copy.deepcopy(raw), canvas, extract_backgrounds=extract_bg)
    scene_stored = _put_json(job_id, S.TEXT_TRANSCRIBE, attempt, "scene.json", scene)
    layout_stored = _put_json(job_id, S.TEXT_TRANSCRIBE, attempt, "layout.json",
                              {"blocks": blocks, "preservedLettering": preserved})
    pointers = {"transcription": raw_stored["key"], "scene": scene_stored["key"],
                "layout": layout_stored["key"], "blocks": len(blocks),
                "textBackgrounds": len(scene["shapeLayers"])}
    jobs.record_artifacts(job_id, S.TEXT_TRANSCRIBE, attempt, pointers)
    store.set_fields(job_id, warnings=_warnings(job) + warnings)
    return {**pointers, "next": "CLEAN"}


# --------------------------------------------------------------------------
# TEXT_CLEAN
# --------------------------------------------------------------------------


def _layout(job_id, job):
    return artifacts.get_json(job_id, job["artifacts"][S.TEXT_TRANSCRIBE]["layout"])


def _scene(job_id, job):
    return artifacts.get_json(job_id, job["artifacts"][S.TEXT_TRANSCRIBE]["scene"])


def removal_regions(blocks, scene):
    """Mask regions for the initial clean: each text block, plus extracted panels."""
    regions = [{**b["box"], "pad": b["maskPad"]} for b in blocks]
    for shape in scene.get("shapeLayers") or []:
        regions.append({"x": shape["x"], "y": shape["y"], "width": shape["width"],
                        "height": shape["height"], "pad": 2, "radius": shape.get("radius", 0)})
    return regions


def clean_stage(job_id):
    job = jobs.get_job_unscoped(job_id)
    jobs.set_stage(job_id, S.TEXT_CLEAN)
    attempt = store.next_counter(job, "cleanAttempts")
    store.set_fields(job_id, cleanAttempts=attempt)
    canvas = _canvas(job)
    original = artifacts.get_bytes(job_id, job["artifacts"][S.TEXT_INGEST]["original"])
    lay, scene = _layout(job_id, job), _scene(job_id, job)
    blocks = lay["blocks"]
    correction = job.get("pendingCleanCorrection")
    current = job.get("currentClean")

    if not blocks and not correction:
        # Nothing to remove: the original IS the background, and no editable copy
        # of baked text sits on it, so this is not "original under its own text".
        stored = _put_png(job_id, S.TEXT_CLEAN, attempt, "selected.png", original)
        pointer = {"attempt": attempt, "selected": stored["key"], "sha256": stored["sha256"],
                   "edited": False, "aligned": True}
        jobs.record_artifacts(job_id, S.TEXT_CLEAN, attempt, pointer)
        store.set_fields(job_id, currentClean=pointer)
        return {**pointer, "next": "BUILD"}

    if correction and current and current.get("selected"):
        source = artifacts.get_bytes(job_id, current["selected"])
        regions = [{**r, "pad": max(8, round(canvas["width"] * 0.008))} for r in correction["regions"]]
        prompt = _fill("text-html-clean-correction",
                       defects=json.dumps(correction["defects"], ensure_ascii=False))
        mode = "correction"
    else:
        source = original
        regions = removal_regions(blocks, scene)
        extracted = [s for s in scene.get("shapeLayers") or []]
        prompt = _fill(
            "text-html-clean",
            panel_rule=(
                "Also remove the listed flat text-background panels completely (their fill, "
                "border and shadow) and reconstruct what is behind them; they are rebuilt "
                "separately. Keep every other panel, button, ribbon or card."
                if extracted else
                "Keep every text-background panel, button, ribbon, card and badge exactly; "
                "remove only the lettering on them and restore the panel's own surface."),
            blocks=json.dumps(
                [{"text": b["text"], **b["box"]} for b in blocks]
                + [{"panel": s["id"], "x": s["x"], "y": s["y"], "width": s["width"],
                    "height": s["height"]} for s in extracted],
                ensure_ascii=False),
        )
        mode = "correction-from-original" if correction else "initial"

    repaint = clean.repaint_mask((canvas["width"], canvas["height"]), regions)
    try:
        result = clean.edit(source, repaint, prompt, operation_id=f"{job_id}:clean:{attempt}")
    except clean.EditMisaligned as exc:
        result = {"aligned": False, "error": exc.message}

    pointer = {"attempt": attempt, "mode": mode, "aligned": bool(result.get("aligned")),
               "edited": True}
    if result.get("raw"):
        pointer["providerOutput"] = _put_png(job_id, S.TEXT_CLEAN, attempt, "provider-output.png", result["raw"])["key"]
        pointer["normalized"] = _put_png(job_id, S.TEXT_CLEAN, attempt, "normalized.png", result["normalized"])["key"]
        pointer["mask"] = _put_png(job_id, S.TEXT_CLEAN, attempt, "mask.png", result["mask"])["key"]
        pointer.update({k: result[k] for k in ("alignment", "editFraction", "requestId", "model", "frame")})
    if result.get("error"):
        pointer["error"] = result["error"]

    if not pointer["aligned"]:
        jobs.record_artifacts(job_id, S.TEXT_CLEAN, attempt, pointer)
        if jobs.bump_counter(job_id, "imageCorrections", conf.TEXT_HTML_MAX_IMAGE_CORRECTIONS) is not None:
            # The one image correction is spent on a fresh edit of the original.
            store.set_fields(job_id, pendingCleanCorrection=None)
            return {**pointer, "next": "CLEAN"}
        if any(select.usable(c) for c in (job.get("candidates") or {}).values()):
            return {**pointer, "next": "FINALIZE"}
        raise clean.EditMisaligned(
            pointer.get("error") or
            f"The image editor's output is misaligned with the source "
            f"(difference {pointer.get('alignment')}); no usable background exists.")

    stored = _put_png(job_id, S.TEXT_CLEAN, attempt, "selected.png", result["selected"])
    pointer.update({"selected": stored["key"], "sha256": stored["sha256"],
                    "source": current.get("selected") if mode == "correction" else
                    job["artifacts"][S.TEXT_INGEST]["original"]})
    if pointer.get("editFraction", 0) > clean.LARGE_EDIT_FRACTION:
        store.set_fields(job_id, warnings=_warnings(job) + [layout._warning(
            "LARGE_TEXT_REMOVAL_AREA",
            f"Text removal repainted {pointer['editFraction']:.0%} of the image; check the artwork "
            "around the text carefully.")])
    jobs.record_artifacts(job_id, S.TEXT_CLEAN, attempt, pointer)
    store.set_fields(job_id, currentClean=pointer, pendingCleanCorrection=None)
    return {**pointer, "next": "BUILD"}


# --------------------------------------------------------------------------
# TEXT_BUILD
# --------------------------------------------------------------------------


def _latest_candidate(job):
    candidates = job.get("candidates") or {}
    if not candidates:
        return None
    return candidates[max(candidates, key=int)]


def build(job_id):
    job = jobs.get_job_unscoped(job_id)
    jobs.set_stage(job_id, S.TEXT_BUILD)
    revision = store.next_counter(job, "revision")
    store.set_fields(job_id, revision=revision)
    canvas = _canvas(job)
    current = job["currentClean"]

    previous = _latest_candidate(job)
    scene_key = job.get("pendingSceneKey") or (previous or {}).get("sceneKey") \
        or job["artifacts"][S.TEXT_TRANSCRIBE]["scene"]
    scene = layout.validate_scene(artifacts.get_json(job_id, scene_key), canvas)

    background = artifacts.get_bytes(job_id, current["selected"])
    delivered = media.publish(background, job_id=job_id, asset_id=f"background-c{current['attempt']}")
    assets = {"background": delivered["url"]}

    html = assemble_html.assemble(scene, assets, canvas)
    fitted = {}
    if scene["textLayers"]:
        # Measured in Chromium with the real font files (lib/render.py), then
        # written back into the scene so the HTML carries the fitted size.
        fitted = renderer.fit_text_layers(html, canvas) or {}
        by_element = {v: k for k, v in assemble_html.element_ids(scene).items()}
        for element_id, change in fitted.items():
            layer_id = by_element.get(element_id)
            for layer in scene["textLayers"]:
                if layer["id"] == layer_id and change.get("fitted"):
                    layer["fontSize"] = int(change["fitted"])
        if fitted:
            scene = layout.validate_scene(scene, canvas)
            html = assemble_html.assemble(scene, assets, canvas)
    check_html(html, delivered["url"], scene)

    scene_stored = _put_json(job_id, S.TEXT_BUILD, revision, "scene.json", scene)
    html_stored = artifacts.put_bytes(
        artifacts.artifact_key(job_id, S.TEXT_BUILD, revision, "design.html"),
        html.encode("utf-8"), "text/html; charset=utf-8")
    record = {
        "revision": revision,
        "cleanAttempt": current["attempt"],
        "sceneKey": scene_stored["key"],
        "htmlKey": html_stored["key"],
        "htmlHash": html_stored["sha256"],
        "backgroundKey": current["selected"],
        "backgroundSha256": current["sha256"],
        "backgroundUrl": delivered["url"],
        "backgroundPublicId": delivered["publicId"],
        "providerOutputKey": current.get("providerOutput"),
        "maskKey": current.get("mask"),
        "fitted": fitted,
        "findings": [],
    }
    store.record_candidate(job_id, revision, record)
    store.set_fields(job_id, pendingSceneKey=None)
    return {"revision": revision, "html": html_stored["key"], "next": "RENDER"}


_FORBIDDEN_HTML = ("<script", "<svg", "<iframe", "<style", "javascript:", "background-image",
                   "@import", "<link", "<object", "<embed")


def check_html(html, background_url, scene):
    """Structural checks on the built HTML, beyond what the builder guarantees.

    Fails rather than delivers: the builder is deterministic, so a failure here
    means a contract regression, not a model mistake.
    """
    import re

    lowered = html.lower()
    problems = [f"forbidden construct {bad!r}" for bad in _FORBIDDEN_HTML if bad in lowered]
    if re.search(r"\son[a-z]+\s*=", lowered):
        problems.append("event handler attribute")
    if not html.startswith('<div class="image container"'):
        problems.append("root is not .image.container")
    if html.count('class="content"') != 1 or html.count('class="box"') != 1:
        problems.append("missing or repeated .content/.box")
    if html.count('<img class="background"') != 1:
        problems.append("there must be exactly one background image")
    urls = set(re.findall(r'src="([^"]+)"', html))
    if urls != {assemble_html._attr(background_url)}:
        problems.append("asset references differ from the published background")
    words = html.count('<div class="words ')
    if words != len(scene["textLayers"]) + len(scene.get("shapeLayers") or []):
        problems.append("layer count does not match the scene")
    ids = re.findall(r'\sid="([^"]+)"', html)
    if len(ids) != len(set(ids)):
        problems.append("duplicate ids")
    if problems:
        raise LayeredDesignError("The built HTML breaks the editor contract: " + "; ".join(problems),
                                 stage=S.TEXT_BUILD, code=Code.ASSEMBLY_FAILED)


# --------------------------------------------------------------------------
# TEXT_RENDER
# --------------------------------------------------------------------------


def render_stage(job_id):
    job = jobs.get_job_unscoped(job_id)
    jobs.set_stage(job_id, S.TEXT_RENDER)
    candidate = _latest_candidate(job)
    revision = candidate["revision"]
    canvas = _canvas(job)
    html = artifacts.get_bytes(job_id, candidate["htmlKey"]).decode("utf-8")
    scene = artifacts.get_json(job_id, candidate["sceneKey"])

    result = renderer.render(html, canvas, scene)
    native = _put_png(job_id, S.TEXT_RENDER, revision, "native.png", result["native"])
    feed = _put_png(job_id, S.TEXT_RENDER, revision, "feed.png", result["feed"])
    checks = result["checks"]
    checks_stored = _put_json(job_id, S.TEXT_RENDER, revision, "checks.json", checks)
    if checks.get("textLayers") != len(scene["textLayers"]):
        raise LayeredDesignError(
            f"{len(scene['textLayers'])} text layers were built but {checks.get('textLayers')} rendered.",
            stage=S.TEXT_RENDER, code=Code.RENDER_FAILED)
    candidate.update({"nativeKey": native["key"], "nativeSha256": native["sha256"],
                      "feedKey": feed["key"], "checksKey": checks_stored["key"],
                      "renderProblems": checks.get("problems") or []})
    store.record_candidate(job_id, revision, candidate)
    return {"revision": revision, "native": native["key"], "next": "REVIEW"}


# --------------------------------------------------------------------------
# TEXT_REVIEW
# --------------------------------------------------------------------------


def review_stage(job_id):
    job = jobs.get_job_unscoped(job_id)
    jobs.set_stage(job_id, S.TEXT_REVIEW)
    candidate = _latest_candidate(job)
    revision = candidate["revision"]
    canvas = _canvas(job)
    lay = _layout(job_id, job)
    blocks = lay["blocks"]
    scene = artifacts.get_json(job_id, candidate["sceneKey"])
    by_id = {layer["id"]: layer for layer in scene["textLayers"]}

    original = artifacts.get_bytes(job_id, job["artifacts"][S.TEXT_INGEST]["original"])
    background = artifacts.get_bytes(job_id, candidate["backgroundKey"])
    native = artifacts.get_bytes(job_id, candidate["nativeKey"])
    checks = artifacts.get_json(job_id, candidate["checksKey"])

    listing = [{"id": b["id"], "text": b["text"],
                "box": {k: by_id[b["id"]][k] for k in ("x", "y", "width", "height")}
                if b["id"] in by_id else b["box"]} for b in blocks]
    prompt = _fill(
        "text-html-review", width=canvas["width"], height=canvas["height"],
        blocks=json.dumps(listing, ensure_ascii=False),
        preserved=json.dumps(lay.get("preservedLettering") or [], ensure_ascii=False) or "[]",
    )
    verdict = vision.analyze(
        prompt, (original, background, native), schema=review.REVIEW_SCHEMA,
        schema_name="text_html_review_v1", model=conf.REVIEW_MODEL,
        operation_id=f"{job_id}:review:{revision}", detail="original",
    )
    changes = {}
    if (job.get("currentClean") or {}).get("edited", True) and blocks:
        changes = clean.region_changes(original, background, {b["id"]: b["box"] for b in blocks})
    element_ids = assemble_html.element_ids(scene)
    found = review.findings(verdict, checks, changes, blocks, element_ids, clean.NO_CHANGE_LEVEL)

    image_ok = int(job.get("imageCorrections") or 0) < conf.TEXT_HTML_MAX_IMAGE_CORRECTIONS
    html_ok = int(job.get("htmlCorrections") or 0) < conf.TEXT_HTML_MAX_HTML_CORRECTIONS
    nxt, reason = review.decide(found, image_available=image_ok, html_available=html_ok)
    patch = None

    if nxt == "CLEAN":
        if jobs.bump_counter(job_id, "imageCorrections", conf.TEXT_HTML_MAX_IMAGE_CORRECTIONS) is None:
            nxt, reason = review.decide(found, image_available=False, html_available=html_ok)
        else:
            image_findings = [f for f in found if f["kind"] == "image" and f.get("region")]
            regions = [f["region"] for f in image_findings] or [b["box"] for b in blocks]
            store.set_fields(job_id, pendingCleanCorrection={
                "regions": regions,
                "defects": [{"problem": f["code"], "detail": f["message"], **(f.get("region") or {})}
                            for f in found if f["kind"] == "image"],
                "fromRevision": revision,
            })
    if nxt == "BUILD":
        if jobs.bump_counter(job_id, "htmlCorrections", conf.TEXT_HTML_MAX_HTML_CORRECTIONS) is None:
            nxt, reason = "FINALIZE", "CORRECTION_EXHAUSTED"
        else:
            patched = copy.deepcopy(scene)
            patch = review.patch_scene(patched, verdict, checks, element_ids, canvas)
            if not patch:
                nxt, reason = "FINALIZE", "REPAIR_NO_PROGRESS"
            else:
                stored = _put_json(job_id, S.TEXT_REVIEW, revision, "scene-patched.json",
                                   layout.validate_scene(patched, canvas))
                store.set_fields(job_id, pendingSceneKey=stored["key"])

    record = {"verdict": verdict, "findings": found, "regionChanges": changes,
              "decision": nxt, "reason": reason, "patch": patch}
    stored = _put_json(job_id, S.TEXT_REVIEW, revision, "review.json", record)
    candidate.update({"reviewKey": stored["key"], "findings": found, "decision": nxt,
                      "decisionReason": reason})
    store.record_candidate(job_id, revision, candidate)
    return {"revision": revision, "review": stored["key"], "reason": reason,
            "blocking": sum(1 for f in found if f["severity"] == "blocking"), "next": nxt}


# --------------------------------------------------------------------------
# TEXT_FINALIZE
# --------------------------------------------------------------------------


def finalize(job_id, failure=None):
    job = jobs.get_job_unscoped(job_id)
    error = None
    if failure:
        error = failure_error(failure)
        # Every stage records itself on the job as it starts, so the stage still
        # recorded is the one that failed.
        error["stage"] = job.get("stage") or S.TEXT_FINALIZE
    jobs.set_stage(job_id, S.TEXT_FINALIZE)
    chosen, ranking = select.choose(job.get("candidates"))

    if chosen is None:
        jobs.mark_failed(job_id, error or {
            "stage": S.TEXT_FINALIZE, "code": Code.INTERNAL, "category": "technical",
            "message": "No usable candidate was produced.", "retryable": False})
        return {"status": "FAILED", "next": "END"}

    html = artifacts.get_bytes(job_id, chosen["htmlKey"])
    if artifacts.sha256_hex(html) != chosen["htmlHash"]:
        raise LayeredDesignError("The stored HTML no longer matches its recorded hash.",
                                 stage=S.TEXT_FINALIZE, code=Code.FINAL_HASH_MISMATCH)
    scene = artifacts.get_json(job_id, chosen["sceneKey"])
    lay = _layout(job_id, job)
    canvas = _canvas(job)
    native = artifacts.get_bytes(job_id, chosen["nativeKey"])
    preview = media.publish(native, job_id=job_id, asset_id=f"preview-r{chosen['revision']}")

    stop = (error or {}).get("code") or chosen.get("decisionReason") or "UNREVIEWED"
    warnings = select.warnings_for(chosen, _warnings(job))
    if error:
        warnings.append({"code": "LATER_STAGE_FAILED", "severity": "warning",
                         "affectedElementIds": [],
                         "message": f"{error.get('stage')} failed after this candidate was built: {error.get('message')}",
                         "suggestedAction": "Review the result; a retry may improve it."})
    fonts = sorted({b["sourceFont"] for b in lay["blocks"]})
    if lay["blocks"]:
        warnings.append({"code": "FONT_SUBSTITUTED", "severity": "info",
                         "affectedElementIds": [b["id"] for b in lay["blocks"]],
                         "message": f"Text is set in {layout.EDITOR_FONT}, the editor/renderer font; "
                                    f"source typefaces were described as: {', '.join(fonts)[:300]}.",
                         "suggestedAction": "Choose a closer font in the editor if needed."})
    outcome = select.outcome(warnings, stop, chosen["revision"])
    status = "SUCCEEDED" if outcome["publishReady"] else "SUCCEEDED_WITH_WARNINGS"

    manifest = [
        {"assetId": "background", "key": chosen["backgroundKey"], "sha256": chosen["backgroundSha256"],
         "url": chosen["backgroundUrl"]},
        {"assetId": "preview", "key": chosen["nativeKey"], "sha256": chosen["nativeSha256"],
         "url": preview["url"]},
    ]
    result = {
        "jobId": job_id,
        "status": status,
        "pipelineVersion": conf.TEXT_HTML_PIPELINE_VERSION,
        "result": {
            "html": html.decode("utf-8"),
            "htmlHash": chosen["htmlHash"],
            "backgroundUrl": chosen["backgroundUrl"],
            "previewUrl": preview["url"],
            "width": canvas["width"],
            "height": canvas["height"],
            "textLayers": text_layers(scene, lay["blocks"]),
            "textBackgrounds": text_backgrounds(scene, lay["blocks"]),
            "preservedLettering": lay.get("preservedLettering") or [],
            "warnings": warnings,
            "needsReview": outcome["needsReview"],
            "publishReady": outcome["publishReady"],
            "qualityPassed": outcome["qualityPassed"],
            "stopReason": stop,
            "selectedRevision": chosen["revision"],
            "designSelection": ranking,
            "assets": manifest,
            "assetManifestHash": artifacts.canonical_manifest_hash(manifest),
            "artifacts": {
                "originalKey": job["artifacts"][S.TEXT_INGEST]["original"],
                "providerOutputKey": chosen.get("providerOutputKey"),
                "cleanedKey": chosen["backgroundKey"],
                "maskKey": chosen.get("maskKey"),
                "htmlKey": chosen["htmlKey"],
                "renderKey": chosen["nativeKey"],
                "reviewKey": chosen.get("reviewKey"),
            },
            "corrections": {"image": int(job.get("imageCorrections") or 0),
                            "html": int(job.get("htmlCorrections") or 0)},
            "diagnostics": {"error": error} if error else None,
        },
    }
    stored =_put_json(job_id, S.TEXT_FINALIZE, chosen["revision"], "result.json", result)
    keep = [stored["key"], chosen["htmlKey"], chosen["sceneKey"], chosen["backgroundKey"],
            chosen["nativeKey"], job["requestKey"], job["artifacts"][S.TEXT_INGEST]["original"]]
    if chosen.get("reviewKey"):
        keep.append(chosen["reviewKey"])
    artifacts.retain(job_id, keep)
    store.mark_delivered(job_id, status, stored["key"], outcome)
    return {"status": status, "result": stored["key"], "next": "END"}


def text_layers(scene, blocks):
    by_block = {b["id"]: b for b in blocks}
    elements = assemble_html.element_ids(scene)
    shapes = assemble_html.shape_element_ids(scene) if scene.get("shapeLayers") else {}
    out = []
    for layer in sorted(scene["textLayers"], key=lambda item: (item["zIndex"], item["id"])):
        block = by_block.get(layer["id"], {})
        out.append({
            "id": layer["id"],
            "elementId": elements[layer["id"]],
            "role": layer["role"],
            "semanticRole": block.get("semanticRole"),
            "text": layer["text"],
            "x": layer["x"], "y": layer["y"], "width": layer["width"], "height": layer["height"],
            "zIndex": layer["zIndex"],
            "fontFamily": layer["fontFamily"],
            "sourceFont": block.get("sourceFont"),
            "fontSize": layer["fontSize"],
            "fontWeight": layer["fontWeight"],
            "color": layer["color"],
            "align": layer["align"],
            "direction": layer["direction"],
            "lineHeight": layer["lineHeight"],
            "lineCount": block.get("lineCount"),
            "letterSpacing": layer.get("letterSpacing", 0.0),
            "strokeColor": layer.get("strokeColor"),
            "strokeWidth": layer.get("strokeWidth", 0.0),
            "rotationDeg": block.get("rotationDeg", 0.0),
            "backgroundId": block.get("backgroundId"),
            "backgroundElementId": shapes.get(block.get("backgroundId")),
        })
    return out


def text_backgrounds(scene, blocks):
    owner = {b.get("backgroundId"): b["id"] for b in blocks if b.get("backgroundId")}
    shapes = assemble_html.shape_element_ids(scene) if scene.get("shapeLayers") else {}
    return [
        {"id": s["id"], "elementId": shapes[s["id"]], "forTextId": owner.get(s["id"]),
         "kind": s["kind"], "x": s["x"], "y": s["y"], "width": s["width"], "height": s["height"],
         "color": s["color"], "radius": s.get("radius", 0), "zIndex": s["zIndex"]}
        for s in scene.get("shapeLayers") or []
    ]


#: Lambda reports a raised exception to Step Functions by class name.
_CODES = {
    "InvalidScene": Code.INVALID_SCENE, "InvalidModelJson": Code.INVALID_MODEL_JSON,
    "ProviderError": Code.PROVIDER_ERROR, "ProviderTimeout": Code.PROVIDER_TIMEOUT,
    "ProviderRateLimited": Code.PROVIDER_RATE_LIMITED,
    "ProviderOutcomeUnknown": Code.PROVIDER_OUTCOME_UNKNOWN,
    "MediaDeliveryUnavailable": Code.MEDIA_DELIVERY_UNAVAILABLE,
    "RenderFailed": Code.RENDER_FAILED, "FontMissing": Code.FONT_MISSING,
    "EditMisaligned": Code.EDIT_MISALIGNED, "SourceInvalid": Code.INVALID_REQUEST,
    "ReferenceFetchFailed": Code.REFERENCE_FETCH_FAILED, "AssemblyFailed": Code.ASSEMBLY_FAILED,
}


def failure_error(failure):
    """Recover the structured error from a Step Functions `{Error, Cause}`."""
    error = {"stage": S.TEXT_FINALIZE, "code": Code.INTERNAL, "category": "technical",
             "message": "The job failed.", "retryable": False}
    if not isinstance(failure, dict):
        return error
    name = failure.get("Error") or ""
    try:
        cause = json.loads(failure.get("Cause") or "{}")
    except ValueError:
        cause = {}
    message = cause.get("errorMessage") if isinstance(cause, dict) else None
    if name in ("States.Timeout", "Sandbox.Timedout", "States.TaskFailed") and not message:
        message = f"A stage did not complete ({name})."
    error["code"] = _CODES.get(name, error["code"])
    if message:
        # A stage message is caller-safe by construction (lib/errors.py).
        error["message"] = str(message)[:500]
    return error
