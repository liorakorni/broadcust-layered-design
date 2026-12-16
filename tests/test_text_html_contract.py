"""Image-to-text-HTML: input validation, scene/HTML contract, escaping, RTL/LTR."""

import copy
import re

import pytest

from lib import assemble_html
from lib.errors import InvalidRequest, InvalidScene, Unauthorized
from lib.text_html import layout, request as text_request
from lib.text_html.stages import _fill, check_html, decode_source, SourceInvalid
from tests import text_html_support as t

CANVAS = {"width": t.W, "height": t.H}
URL = "https://res.cloudinary.com/test/bg.png"


# --- input -----------------------------------------------------------------


def test_minimal_request_and_alias():
    req = text_request.parse({"requestId": "r1", "referenceImageUrl": t.URL})
    assert req.imageUrl == t.URL and req.extractTextBackgrounds is False and req.instructions is None


@pytest.mark.parametrize("payload, fragment", [
    ({"requestId": "r1"}, "imageUrl is required"),
    ({"requestId": "r1", "imageUrl": "http://res.cloudinary.com/a.png"}, "https"),
    ({"requestId": "r1", "imageUrl": "https://evil.example/a.png"}, "authorized origin"),
    ({"requestId": "r1", "imageUrl": "https://res.cloudinary.com/a/%2e%2e/b.png"}, "path"),
    ({"requestId": "r1", "imageUrl": t.URL, "instructions": 5}, "string"),
    ({"requestId": "r1", "imageUrl": t.URL, "instructions": "x" * 4001}, "4000"),
    ({"requestId": "r1", "imageUrl": t.URL, "extractTextBackgrounds": "false"}, "boolean"),
    ({"requestId": "r1", "imageUrl": t.URL, "tenantId": "other"}, "Extra inputs"),
    ({"requestId": "bad id!", "imageUrl": t.URL}, "requestId"),
    ("not an object", "JSON object"),
])
def test_invalid_requests_are_rejected(payload, fragment):
    with pytest.raises(InvalidRequest) as exc:
        text_request.parse(payload)
    assert fragment.lower() in exc.value.message.lower()


def test_caller_asset_scope_is_enforced():
    caller = {"ownerScope": "a", "allowedImagePrefixes": ["https://res.cloudinary.com/broadcust/image/upload/tenant-a/"]}
    with pytest.raises(Unauthorized):
        text_request.parse({"requestId": "r1", "imageUrl": t.URL}, caller)
    ok = "https://res.cloudinary.com/broadcust/image/upload/tenant-a/post.png"
    assert text_request.parse({"requestId": "r1", "imageUrl": ok}, caller).imageUrl == ok


def test_redesign_instructions_are_warned_not_performed():
    warnings = text_request.instruction_warnings("Please translate the headline and add a logo")
    assert {w["code"] for w in warnings} == {"INSTRUCTION_NOT_SUPPORTED"}
    assert len(warnings) == 2
    assert text_request.instruction_warnings("Keep phone numbers LTR. Preserve exact Hebrew.") == []


def test_source_keeps_oriented_dimensions_and_rejects_bad_images():
    from PIL import Image

    img = Image.new("RGB", (600, 900), (1, 2, 3))
    exif = img.getexif()
    exif[0x0112] = 6  # rotate 90 CW on display
    buf = t.io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    oriented, _ = decode_source(buf.getvalue())
    assert oriented.size == (900, 600)        # oriented, not forced to a square

    with pytest.raises(SourceInvalid):
        decode_source(b"not an image")
    with pytest.raises(SourceInvalid):
        decode_source(t.png(Image.new("RGB", (64, 64))))       # too small
    frames = [Image.new("RGB", (300, 300), c) for c in ((0, 0, 0), (255, 255, 255))]
    buf = t.io.BytesIO()
    frames[0].save(buf, format="PNG", save_all=True, append_images=frames[1:])
    with pytest.raises(SourceInvalid):
        decode_source(buf.getvalue())         # animated


# --- scene and HTML --------------------------------------------------------


def build(doc=None, extract=False):
    return layout.build_scene(copy.deepcopy(doc or t.transcription()), CANVAS,
                              extract_backgrounds=extract)


def test_blocks_become_separate_validated_text_layers():
    scene, blocks, warnings, preserved = build()
    assert [l["role"] for l in scene["textLayers"]] == ["title", "cta", "userInformation"]
    title, cta, phone = scene["textLayers"]
    assert title["direction"] == "rtl" and title["align"] == "right"
    assert phone["direction"] == "ltr"       # phone/URL stays LTR on a Hebrew design
    assert {title["fontSize"], cta["fontSize"], phone["fontSize"]} == {72, 48, 32}
    assert title["text"] == 'מבצע חורף <גדול> & "חם"'   # exact, no correction
    assert scene["shapeLayers"] == []                   # backgrounds stay in the image
    assert preserved[0]["text"] == "ACME"
    assert any(w["code"] == "LETTERING_KEPT_IN_IMAGE" for w in warnings)


def test_html_uses_existing_contract_and_escapes_text():
    scene, *_ = build()
    html = assemble_html.assemble(scene, {"background": URL}, CANVAS)
    check_html(html, URL, scene)
    assert html.startswith(f'<div class="image container" style="opacity:1;width:{t.W}px;height:{t.H}px;')
    assert f'<img class="background" id="background-1" src="{URL}"' in html
    assert "&lt;גדול&gt; &amp; &quot;חם&quot;" in html
    assert "<גדול>" not in html
    for number in (1001, 1002, 1003):
        assert f'class="words d{number} fxs" id="text-{number}"' in html
    assert 'direction:ltr' in html and 'direction:rtl' in html
    # Every layer is a direct child of .box (6-space indent in the builder).
    children = re.findall(r"^      <(\w+) class=\"(\w+)", html, flags=re.M)
    assert [c[1] for c in children] == ["background", "words", "words", "words"]
    assert "line-height:1.1;" in html and "px;line-height" not in html.replace("font-size", "")


def test_text_backgrounds_use_code_owned_shape_convention():
    scene, blocks, warnings, _ = build(extract=True)
    assert len(scene["shapeLayers"]) == 1
    shape = scene["shapeLayers"][0]
    assert shape["kind"] == "panel" and shape["radius"] == t.CTA_PANEL["height"] // 2
    assert scene["effects"] == [{"id": shape["effect"], "kind": "ctaBackground", "owner": "layout", "note": None}]
    assert blocks[1]["backgroundId"] == shape["id"]
    html = assemble_html.assemble(scene, {"background": URL}, CANVAS)
    check_html(html, URL, scene)
    assert 'class="words d3001" id="text-background-2" data-role="decoration" data-shape="panel"' in html
    assert html.index('id="text-background-2"') < html.index('id="text-1001"')  # behind its text


def test_complex_background_stays_rasterized_with_warning():
    scene, _, warnings, _ = build(t.transcription(cta_background="complex"), extract=True)
    assert scene["shapeLayers"] == []
    assert any(w["code"] == "TEXT_BACKGROUND_NOT_EXTRACTED" for w in warnings)


def test_no_text_detected_is_reported_not_invented():
    doc = t.transcription()
    doc["blocks"] = []
    scene, blocks, warnings, _ = build(doc)
    assert scene["textLayers"] == [] and blocks == []
    assert any(w["code"] == "NO_EDITABLE_TEXT" for w in warnings)


def test_rotation_and_shadow_are_disclosed():
    doc = t.transcription()
    doc["blocks"][0]["rotationDeg"] = -8
    doc["blocks"][0]["hasShadow"] = True
    _, blocks, warnings, _ = build(doc)
    codes = {w["code"] for w in warnings}
    assert {"CONTRACT_CONFLICT", "TEXT_EFFECT_NOT_REPRESENTED"} <= codes
    assert blocks[0]["maskPad"] > layout._mask_pad(72, 0, False)   # shadow is masked too


def test_scaled_frame_is_mapped_back_but_other_aspect_refused():
    doc = t.transcription()
    doc["imageWidth"], doc["imageHeight"] = t.W // 2, t.H // 2
    for b in doc["blocks"]:
        for k in ("x", "y", "width", "height"):
            b[k] //= 2
        b["fontSizePx"] //= 2
    scene, *_ = build(doc)
    assert scene["textLayers"][0]["x"] == t.TITLE_BOX["x"]
    doc["imageWidth"] = 999
    with pytest.raises(InvalidScene):
        build(doc)


def test_too_many_blocks_is_a_contract_conflict():
    doc = t.transcription()
    doc["blocks"] = doc["blocks"][:1] * 61
    with pytest.raises(InvalidScene) as exc:
        build(doc)
    assert exc.value.code == "CONTRACT_CONFLICT"


def test_invalid_model_colour_is_refused():
    doc = t.transcription()
    doc["blocks"][0]["color"] = "red; background-image:url(x)"
    with pytest.raises(InvalidScene):
        build(doc)


def test_prompt_data_with_braces_is_inserted_verbatim():
    text = _fill("text-html-clean-correction", defects='[{"text": "{price}"}]')
    assert '{price}' in text


def test_html_validator_rejects_contract_breaks():
    scene, *_ = build()
    html = assemble_html.assemble(scene, {"background": URL}, CANVAS)
    with pytest.raises(Exception):
        check_html(html.replace("</div>", "<script>x()</script></div>", 1), URL, scene)
    with pytest.raises(Exception):
        check_html(html, "https://res.cloudinary.com/other.png", scene)
