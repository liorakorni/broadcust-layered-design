"""Review findings, the repair decision, bounded patches and candidate selection."""

import copy

from lib.text_html import layout, review, select
from tests import text_html_support as t

CANVAS = {"width": t.W, "height": t.H}


def scene_and_blocks():
    scene, blocks, _, _ = layout.build_scene(copy.deepcopy(t.transcription()), CANVAS,
                                             extract_backgrounds=False)
    return scene, blocks


IDS = {"block-1": "text-1001", "block-2": "text-1002", "block-3": "text-1003"}


def test_residual_text_routes_to_image_then_never_twice():
    _, blocks = scene_and_blocks()
    found = review.findings(t.good_verdict(residualLettering=[{"text": "x", **t.TITLE_BOX}]),
                            {}, {}, blocks, IDS, 3)
    assert review.decide(found, image_available=True, html_available=True)[0] == "CLEAN"
    assert review.decide(found, image_available=False, html_available=True) == ("FINALIZE", "CORRECTION_EXHAUSTED")


def test_layout_routes_to_html_only():
    _, blocks = scene_and_blocks()
    verdict = t.good_verdict()
    verdict["blocks"][2]["lineBreaksOk"] = False
    found = review.findings(verdict, {}, {}, blocks, IDS, 3)
    assert review.decide(found, image_available=True, html_available=True)[0] == "BUILD"


def test_content_mismatch_is_left_for_a_person():
    _, blocks = scene_and_blocks()
    verdict = t.good_verdict()
    verdict["blocks"][0]["textMatches"] = False
    found = review.findings(verdict, {}, {}, blocks, IDS, 3)
    assert review.decide(found, image_available=True, html_available=True) == ("FINALIZE", "NEEDS_HUMAN_REVIEW")


def test_untouched_region_and_render_overflow_are_findings():
    _, blocks = scene_and_blocks()
    checks = {"problems": [{"code": "TEXT_OVERFLOW", "layerId": "text-1003", "message": "wide",
                            "measured": {"axis": "width", "content": 450, "box": 400}}]}
    found = review.findings(t.good_verdict(), checks, {"block-1": 0.4, "block-2": 50}, blocks, IDS, 3)
    codes = {(f["code"], tuple(f["affectedElementIds"])) for f in found}
    assert ("RESIDUAL_TEXT", ("block-1",)) in codes
    assert ("RENDER_TEXT_OVERFLOW", ("block-3",)) in codes


def test_missing_review_of_a_block_is_reported():
    _, blocks = scene_and_blocks()
    verdict = t.good_verdict(blocks=("block-1",))
    found = review.findings(verdict, {}, {}, blocks, IDS, 3)
    assert {f["code"] for f in found} == {"REVIEW_INCOMPLETE"}


def test_patch_is_bounded_and_deterministic():
    scene, _ = scene_and_blocks()
    verdict = t.good_verdict()
    verdict["blocks"][0].update(positionOk=False, dx=5000, dy=-5000, widthScale=9, fontScale=0.01)
    a, b = copy.deepcopy(scene), copy.deepcopy(scene)
    changes = review.patch_scene(a, verdict, {}, IDS, CANVAS)
    assert review.patch_scene(b, verdict, {}, IDS, CANVAS) == changes and a == b
    layer, before = a["textLayers"][0], scene["textLayers"][0]
    assert abs(layer["y"] - before["y"]) <= round(t.H * review.MAX_SHIFT_FRACTION)
    assert layer["fontSize"] >= round(before["fontSize"] * review.SCALE_RANGE[0]) - 1
    assert layer["width"] <= round(before["width"] * review.SCALE_RANGE[1]) + 1
    layout.validate_scene(a, CANVAS)                          # still a valid scene


def test_overflow_patch_grows_the_box_not_the_image():
    scene, _ = scene_and_blocks()
    checks = {"problems": [{"code": "TEXT_OVERFLOW", "layerId": "text-1003",
                            "measured": {"axis": "width", "content": 460, "box": 400}}]}
    changes = review.patch_scene(scene, {"blocks": []}, checks, IDS, CANVAS)
    assert changes and scene["textLayers"][2]["width"] >= 462
    assert scene["imageLayers"][0] == {"id": "background-1", "type": "background", "x": 0, "y": 0,
                                       "width": t.W, "height": t.H, "zIndex": 0, "objectFit": "cover",
                                       "assetId": None, "objectPosition": None, "radius": None}


def test_selection_prefers_clean_background_over_later_revision():
    image_defect = {"severity": "blocking", "kind": "image", "code": "RESIDUAL_TEXT"}
    layout_defect = {"severity": "blocking", "kind": "layout", "code": "TEXT_PLACEMENT"}
    base = {"htmlKey": "h", "backgroundUrl": "u", "nativeKey": "n", "reviewKey": "r"}
    candidates = {
        "1": {**base, "revision": 1, "findings": [layout_defect]},
        "2": {**base, "revision": 2, "findings": [image_defect]},
        "3": {"revision": 3, "htmlKey": "h", "findings": []},        # not rendered: unusable
    }
    chosen, ranking = select.choose(candidates)
    assert chosen["revision"] == 1 and [r["revision"] for r in ranking] == [1, 2]
    assert select.choose({}) == (None, [])


def test_outcome_flags():
    info = [{"severity": "info"}]
    assert select.outcome(info, "APPROVED", 1)["publishReady"] is True
    assert select.outcome(info, "PROVIDER_ERROR", 1)["publishReady"] is False
    blocked = select.outcome([{"severity": "blocking"}], "CORRECTION_EXHAUSTED", 2)
    assert blocked == {"qualityPassed": False, "needsReview": True, "publishReady": False,
                       "selectedRevision": 2, "stopReason": "CORRECTION_EXHAUSTED"}
