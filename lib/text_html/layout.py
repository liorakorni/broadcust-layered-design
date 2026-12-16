"""Transcription JSON from the vision model -> a validated layered-design scene.

The model returns structured data only (never HTML). This module maps it onto
the existing scene schema (lib/schemas.Scene) so that lib/assemble_html.py can
build the HTML exactly as it does for layered designs:

  * one `background` image layer (the cleaned image),
  * one text layer per transcribed block, with an allowed role,
  * optionally one `panel` shape layer per simple text background, owned by the
    layout (docs/CONTRACTS.md section 5, "code-owned shapes").

Everything the contract cannot represent faithfully - rotated text, drop
shadows, a non-installed typeface - is kept as close as the contract allows and
reported as a warning. Nothing is dropped or merged to satisfy the schema.
"""

from __future__ import annotations

import re

import conf
from lib import schemas
from lib.errors import InvalidScene, Stage

#: The renderer ships these families (conf.RENDER_FONT_FAMILIES); text is set in
#: the first one and the source typeface is reported as a substitution.
EDITOR_FONT = conf.RENDER_FONT_FAMILIES[0]

#: Source semantic role -> the editor's allowed role (lib/schemas.ALLOWED_ROLES).
#: Each block keeps its own layer whatever its role; several blocks may share one.
ROLE_MAP = {
    "headline": "title",
    "subheadline": "subtitle",
    "body": "informationItem",
    "cta": "cta",
    "price": "offerDetail",
    "offer": "offerDetail",
    "date": "eventDetail",
    "contact": "userInformation",
    "phone": "userInformation",
    "website": "userInformation",
    "email": "userInformation",
    "address": "userInformation",
    "businessName": "businessName",
    "legal": "informationItem",
    "other": "informationItem",
}
SEMANTIC_ROLES = tuple(ROLE_MAP)

BACKGROUND_KINDS = ("none", "solidPanel", "roundedPanel", "pill", "complex")

TEXT_Z_BASE = 10
BACKGROUND_Z = 5

_BOX = {
    "x": {"type": "integer"},
    "y": {"type": "integer"},
    "width": {"type": "integer"},
    "height": {"type": "integer"},
}

TRANSCRIPTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["imageWidth", "imageHeight", "blocks", "preservedLettering",
                 "instructionConflicts", "notes"],
    "properties": {
        "imageWidth": {"type": "integer"},
        "imageHeight": {"type": "integer"},
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "id", "text", "semanticRole", *_BOX, "fontSizePx", "fontWeight",
                    "color", "align", "direction", "lineHeight", "lineCount",
                    "letterSpacingPx", "outlineColor", "outlineWidthPx", "hasShadow",
                    "rotationDeg", "sourceFont", "confidence", "background",
                ],
                "properties": {
                    "id": {"type": "string"},
                    "text": {"type": "string"},
                    "semanticRole": {"type": "string", "enum": list(SEMANTIC_ROLES)},
                    **_BOX,
                    "fontSizePx": {"type": "integer"},
                    "fontWeight": {"type": "integer"},
                    "color": {"type": "string"},
                    "align": {"type": "string", "enum": ["left", "right", "center"]},
                    "direction": {"type": "string", "enum": ["rtl", "ltr"]},
                    "lineHeight": {"type": "number"},
                    "lineCount": {"type": "integer"},
                    "letterSpacingPx": {"type": "number"},
                    "outlineColor": {"type": ["string", "null"]},
                    "outlineWidthPx": {"type": "number"},
                    "hasShadow": {"type": "boolean"},
                    "rotationDeg": {"type": "number"},
                    "sourceFont": {"type": "string"},
                    "confidence": {"type": "number"},
                    "background": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["kind", "color", *_BOX, "radius"],
                        "properties": {
                            "kind": {"type": "string", "enum": list(BACKGROUND_KINDS)},
                            "color": {"type": ["string", "null"]},
                            "x": {"type": ["integer", "null"]},
                            "y": {"type": ["integer", "null"]},
                            "width": {"type": ["integer", "null"]},
                            "height": {"type": ["integer", "null"]},
                            "radius": {"type": ["integer", "null"]},
                        },
                    },
                },
            },
        },
        "preservedLettering": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "reason", *_BOX],
                "properties": {
                    "text": {"type": "string"},
                    "reason": {"type": "string",
                               "enum": ["logo", "packaging", "photographedSign",
                                        "decorative", "uncertain"]},
                    **_BOX,
                },
            },
        },
        "instructionConflicts": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
}


def _warning(code, message, affected=(), action=None, severity="warning"):
    return {
        "code": code,
        "severity": severity,
        "affectedElementIds": list(affected),
        "message": message,
        "suggestedAction": action,
    }


def _clamp(value, low, high):
    return max(low, min(high, value))


def _box(raw, canvas):
    """Clamp a model box into the canvas; None when nothing is left of it."""
    try:
        x, y, w, h = (int(raw[k]) for k in ("x", "y", "width", "height"))
    except (TypeError, ValueError, KeyError):
        return None
    x0, y0 = _clamp(x, 0, canvas["width"] - 1), _clamp(y, 0, canvas["height"] - 1)
    x1, y1 = _clamp(x + w, 0, canvas["width"]), _clamp(y + h, 0, canvas["height"])
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}


def _rescale(transcription, canvas):
    """Return the transcription in canvas pixels.

    Vision calls use detail="original", which reports the true frame
    (docs/PROBE_RESULTS.md). If the model nevertheless reports a uniformly scaled
    frame of the same aspect, its coordinates are mapped back exactly; a frame
    of a different aspect is refused - those coordinates cannot be trusted.
    """
    width, height = transcription.get("imageWidth"), transcription.get("imageHeight")
    if width == canvas["width"] and height == canvas["height"]:
        return transcription, None
    if not width or not height:
        raise InvalidScene("The transcription did not report the image frame.",
                           stage=Stage.TEXT_TRANSCRIBE, retryable=True)
    if abs((width / height) / (canvas["width"] / canvas["height"]) - 1) > 0.01:
        raise InvalidScene(
            f"The transcription describes a {width}x{height} frame, not the "
            f"{canvas['width']}x{canvas['height']} source.",
            stage=Stage.TEXT_TRANSCRIBE, retryable=True,
        )
    s = canvas["width"] / width

    def scale_box(item):
        for key in ("x", "y", "width", "height"):
            if item.get(key) is not None:
                item[key] = round(item[key] * s)

    for block in transcription["blocks"]:
        scale_box(block)
        block["fontSizePx"] = round(block["fontSizePx"] * s)
        scale_box(block["background"])
        if block["background"].get("radius") is not None:
            block["background"]["radius"] = round(block["background"]["radius"] * s)
    for item in transcription["preservedLettering"]:
        scale_box(item)
    return transcription, _warning(
        "COORDINATES_RESCALED",
        f"The vision model reported a {width}x{height} frame; its coordinates were "
        "scaled uniformly to the source frame.",
        severity="info",
    )


def build_scene(transcription, canvas, *, extract_backgrounds):
    """Return `(scene_dict, blocks, warnings)`.

    `blocks` is the caller-facing list of text layers (with semantic role,
    source font, mask boxes and background linkage), in reading order.
    """
    if not isinstance(transcription, dict) or not isinstance(transcription.get("blocks"), list):
        raise InvalidScene("The transcription has no block list.",
                           stage=Stage.TEXT_TRANSCRIBE, retryable=True)
    if len(transcription["blocks"]) > conf.TEXT_HTML_MAX_BLOCKS:
        raise InvalidScene(
            f"The image has more than {conf.TEXT_HTML_MAX_BLOCKS} text blocks; "
            "the editor cannot represent it as one design.",
            stage=Stage.TEXT_TRANSCRIBE, code="CONTRACT_CONFLICT",
        )
    transcription, rescaled = _rescale(transcription, canvas)
    warnings = [rescaled] if rescaled else []

    text_layers, shape_layers, effects, blocks = [], [], [], []
    seen_text = 0
    for order, raw in enumerate(transcription["blocks"], start=1):
        text = raw.get("text") if isinstance(raw.get("text"), str) else ""
        # Logical order is the model's job; normalise only line endings and the
        # invisible bidi marks a transcription may add. Wording is untouched.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[‎‏‪-‮⁦-⁩]", "", text).strip("\n ")
        if not text.strip():
            warnings.append(_warning(
                "EMPTY_BLOCK_DROPPED",
                f"Transcribed block {raw.get('id')!r} contained no text and was skipped.",
                severity="info"))
            continue
        if len(text) > 2000:
            raise InvalidScene(f"Block {raw.get('id')!r} is longer than 2000 characters.",
                               stage=Stage.TEXT_TRANSCRIBE, retryable=True)
        box = _box(raw, canvas)
        if box is None:
            raise InvalidScene(f"Block {raw.get('id')!r} has no usable box.",
                               stage=Stage.TEXT_TRANSCRIBE, retryable=True)

        seen_text += 1
        layer_id = f"block-{seen_text}"
        element_hint = f"b{seen_text}"
        semantic = raw.get("semanticRole") if raw.get("semanticRole") in ROLE_MAP else "other"
        color = raw.get("color") if isinstance(raw.get("color"), str) and schemas.HEX_COLOR.match(raw.get("color") or "") else None
        if color is None:
            raise InvalidScene(f"Block {raw.get('id')!r} has an invalid colour.",
                               stage=Stage.TEXT_TRANSCRIBE, retryable=True)

        line_count = max(1, int(raw.get("lineCount") or 1), text.count("\n") + 1)
        font_size = _clamp(int(raw.get("fontSizePx") or 16), 6, 512)
        line_height = round(_clamp(float(raw.get("lineHeight") or 1.2), 0.8, 3.0), 3)
        # The box must be tall enough for its own lines, or the renderer reports
        # an overflow that is only a rounding of the model's estimate.
        needed = round(font_size * line_height * line_count) + 2
        if box["height"] < needed:
            box["height"] = min(needed, canvas["height"] - box["y"])

        layer = {
            "id": layer_id,
            "type": "text",
            "role": ROLE_MAP[semantic],
            "contentKey": f"block.{element_hint}",
            "text": text,
            **box,
            "zIndex": min(100, TEXT_Z_BASE + order),
            "fontFamily": EDITOR_FONT,
            "fontSize": font_size,
            "fontWeight": int(_clamp(round(int(raw.get("fontWeight") or 400) / 100) * 100, 100, 900)),
            "color": color,
            "align": raw.get("align") if raw.get("align") in ("left", "right", "center") else "right",
            "direction": raw.get("direction") if raw.get("direction") in ("rtl", "ltr") else "rtl",
            "lineHeight": line_height,
            "letterSpacing": round(_clamp(float(raw.get("letterSpacingPx") or 0.0), -10.0, 40.0), 2),
            "wrap": "nowrap" if line_count == 1 else "wrap",
            "overflow": "shrink",
        }
        stroke = float(raw.get("outlineWidthPx") or 0.0)
        outline_color = raw.get("outlineColor")
        if stroke > 0 and isinstance(outline_color, str) and schemas.HEX_COLOR.match(outline_color):
            layer["strokeWidth"] = round(_clamp(stroke, 0.5, 24.0), 2)
            layer["strokeColor"] = outline_color

        rotation = float(raw.get("rotationDeg") or 0.0)
        source_font = str(raw.get("sourceFont") or "unknown")[:80]
        block = {
            "id": layer_id,
            "sourceId": str(raw.get("id") or "")[:64],
            "semanticRole": semantic,
            "role": layer["role"],
            "text": text,
            "lineCount": line_count,
            "box": dict(box),
            "sourceFont": source_font,
            "fontFamily": EDITOR_FONT,
            "rotationDeg": rotation,
            "hasShadow": bool(raw.get("hasShadow")),
            "confidence": float(raw.get("confidence") or 0.0),
            "backgroundId": None,
            "maskPad": _mask_pad(font_size, stroke, bool(raw.get("hasShadow"))),
        }
        if abs(rotation) > 2:
            warnings.append(_warning(
                "CONTRACT_CONFLICT",
                f"Block {layer_id} is rotated {rotation:g} degrees in the source; the "
                "editor's text layers carry no rotation, so it is placed unrotated.",
                [layer_id], "Check the position and rotate the text in the editor if supported."))
        if block["hasShadow"]:
            warnings.append(_warning(
                "TEXT_EFFECT_NOT_REPRESENTED",
                f"Block {layer_id} has a drop shadow in the source; the editor's text "
                "contract has no shadow property, so the shadow is not reproduced.",
                [layer_id], "Add a shadow in the editor if needed.", severity="info"))
        if block["confidence"] and block["confidence"] < 0.6:
            warnings.append(_warning(
                "LOW_TRANSCRIPTION_CONFIDENCE",
                f"The transcription of block {layer_id} is uncertain; compare it with the original.",
                [layer_id], "Proofread this block against the source image."))

        bg = raw.get("background") or {}
        if extract_backgrounds and bg.get("kind") in ("solidPanel", "roundedPanel", "pill"):
            shape = _panel(bg, layer, canvas, seen_text)
            if shape is None:
                warnings.append(_warning(
                    "TEXT_BACKGROUND_NOT_EXTRACTED",
                    f"The background behind {layer_id} could not be measured reliably "
                    "and stays part of the image.", [layer_id], severity="warning"))
            else:
                shape_layers.append(shape)
                effects.append({"id": shape["effect"],
                                "kind": "ctaBackground" if layer["role"] == "cta" else "panel",
                                "owner": "layout"})
                block["backgroundId"] = shape["id"]
        elif extract_backgrounds and bg.get("kind") == "complex":
            warnings.append(_warning(
                "TEXT_BACKGROUND_NOT_EXTRACTED",
                f"The background behind {layer_id} is complex artwork (texture, gradient, "
                "irregular shape or icon); it stays rasterized in the background image "
                "and is not editable.", [layer_id], severity="warning"))
        text_layers.append(layer)
        blocks.append(block)

    if not text_layers:
        warnings.append(_warning(
            "NO_EDITABLE_TEXT",
            "No editable marketing text was detected. The original image is returned "
            "as the background with no text layers.",
            action="Check the image; if it does contain marketing text, retry with instructions naming it."))

    preserved = []
    for item in transcription.get("preservedLettering") or []:
        box = _box(item, canvas)
        if box:
            preserved.append({"text": str(item.get("text") or "")[:200],
                              "reason": item.get("reason"), "box": box})
    if preserved:
        uncertain = [p for p in preserved if p["reason"] == "uncertain"]
        warnings.append(_warning(
            "LETTERING_KEPT_IN_IMAGE",
            f"{len(preserved)} piece(s) of lettering (logos, packaging, signs or "
            "uncertain artwork) were left in the image as artwork: "
            + "; ".join(p["text"] for p in preserved[:5] if p["text"]),
            action=("Check whether the uncertain lettering should be editable; retry with "
                    "instructions naming it.") if uncertain else None,
            # Lettering the model could not classify may be marketing copy that is
            # now baked into the background: a person must look.
            severity="warning" if uncertain else "info"))
    for conflict in transcription.get("instructionConflicts") or []:
        warnings.append(_warning(
            "INSTRUCTION_NOT_SUPPORTED", str(conflict)[:300],
            action="Edit the returned text in the editor afterwards."))

    scene = {
        "canvas": dict(canvas),
        "textLayers": text_layers,
        "imageLayers": [{
            "id": "background-1", "type": "background", "x": 0, "y": 0,
            "width": canvas["width"], "height": canvas["height"], "zIndex": 0,
            "objectFit": "cover",
        }],
        "shapeLayers": shape_layers,
        "effects": effects,
    }
    validated = validate_scene(scene, canvas)
    return validated, blocks, warnings, preserved


def validate_scene(scene, canvas):
    """The layered pipeline's own scene validator, then back to a plain dict."""
    parsed = schemas.parse_scene(
        scene, canvas["width"], canvas["height"],
        allowed_fonts=set(conf.RENDER_FONT_FAMILIES),
    )
    return parsed.model_dump(mode="json")


def _mask_pad(font_size, stroke, shadow):
    """How far beyond the reported box the lettering's pixels may reach.

    A model box is the line box, a little tight on ascenders, descenders and
    antialiasing; outlines and shadows reach further still.
    """
    pad = max(4, round(font_size * 0.12)) + round(stroke * 2)
    if shadow:
        pad += max(4, round(font_size * 0.25))
    return int(pad)


def _panel(bg, text_layer, canvas, number):
    """A simple background as a code-owned `panel` shape, or None."""
    color = bg.get("color")
    if not isinstance(color, str) or not schemas.HEX_COLOR.match(color):
        return None
    box = _box(bg, canvas) if all(bg.get(k) is not None for k in ("x", "y", "width", "height")) else None
    if box is None:
        return None
    # The panel must actually be behind its text: it contains most of it.
    tx0, ty0 = text_layer["x"], text_layer["y"]
    tx1, ty1 = tx0 + text_layer["width"], ty0 + text_layer["height"]
    ix = max(0, min(tx1, box["x"] + box["width"]) - max(tx0, box["x"]))
    iy = max(0, min(ty1, box["y"] + box["height"]) - max(ty0, box["y"]))
    if ix * iy < 0.6 * text_layer["width"] * text_layer["height"]:
        return None
    radius = int(bg.get("radius") or 0)
    if bg.get("kind") == "pill":
        radius = box["height"] // 2
    elif bg.get("kind") == "solidPanel":
        radius = 0
    radius = _clamp(radius, 0, min(box["width"], box["height"]) // 2)
    return {
        "id": f"text-background-{number}",
        "type": "shape",
        "kind": "panel",
        "effect": f"text-background-{number}",
        **box,
        "zIndex": BACKGROUND_Z,
        "color": color,
        "opacity": 1.0,
        "radius": int(radius),
    }
