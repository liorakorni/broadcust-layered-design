"""Text removal: framing, masks, alignment refusal and preservation outside the mask."""

import io

import pytest
from PIL import Image, ImageChops

from lib.text_html import clean
from tests import text_html_support as t


@pytest.fixture
def editor(monkeypatch):
    def install(mode):
        fake = t.FakeImageEditor(mode)
        monkeypatch.setattr(clean.image_provider, "edit", fake)
        return fake
    return install


def regions():
    return [{**t.TITLE_BOX, "pad": 8}, {**t.PHONE_BOX, "pad": 6}, {**t.CTA_TEXT, "pad": 6}]


def test_letterbox_frame_is_uniform_and_centred():
    framing = clean.frame((1080, 1350))
    assert framing["size"] == (1024, 1536)
    left, top, right, bottom = framing["box"]
    assert abs((right - left) / (bottom - top) - 1080 / 1350) < 0.005
    assert top > 0 and left == 0


def test_pixels_outside_the_mask_are_the_original_exactly(editor):
    fake = editor("good")
    source = t.png(t.source_image())
    repaint = clean.repaint_mask((t.W, t.H), regions())
    out = clean.edit(source, repaint, "remove", operation_id="op")
    assert out["aligned"] and fake.calls[0]["size"] == (1024, 1536)
    original = t.source_image()
    selected = Image.open(io.BytesIO(out["selected"])).convert("RGB")
    assert selected.size == original.size                      # never resized/cropped
    keep = repaint.point(lambda a: 0 if a else 255)
    diff = ImageChops.difference(original, selected).convert("L")
    outside = ImageChops.multiply(diff, keep)
    assert outside.getbbox() is None                           # byte-identical outside
    # The provider's own noise outside the mask did not survive.
    normalized = Image.open(io.BytesIO(out["normalized"])).convert("RGB")
    assert ImageChops.difference(original, normalized).getbbox() is not None
    # Lettering regions were actually repainted.
    changes = clean.region_changes(source, out["selected"], {"title": t.TITLE_BOX})
    assert changes["title"] > clean.NO_CHANGE_LEVEL
    # The photo ("face") is untouched.
    assert ImageChops.difference(original.crop(t.PHOTO_BOX), selected.crop(t.PHOTO_BOX)).getbbox() is None


def test_shifted_edit_is_refused_not_composited(editor):
    editor("shift")
    out = clean.edit(t.png(t.source_image()), clean.repaint_mask((t.W, t.H), regions()), "x", operation_id="op")
    assert out["aligned"] is False and out["selected"] is None
    assert out["alignment"] > clean.ALIGNMENT_TOLERANCE
    assert out["raw"]                                          # kept for diagnosis


def test_wrong_aspect_output_is_never_stretched(editor):
    editor("wrong-aspect")
    with pytest.raises(clean.EditMisaligned):
        clean.edit(t.png(t.source_image()), clean.repaint_mask((t.W, t.H), regions()), "x", operation_id="op")


def test_unchanged_text_region_is_detected():
    source = t.png(t.source_image())
    assert clean.region_changes(source, source, {"t": t.TITLE_BOX})["t"] < clean.NO_CHANGE_LEVEL


def test_mask_respects_rounded_panels_and_padding():
    m = clean.repaint_mask((t.W, t.H), [{**t.CTA_PANEL, "pad": 2, "radius": 60}])
    assert m.getpixel((t.CTA_PANEL["x"] + 240, t.CTA_PANEL["y"] + 60)) == 255
    assert m.getpixel((t.CTA_PANEL["x"] + 1, t.CTA_PANEL["y"] + 1)) == 0   # rounded corner kept
    assert m.getpixel((10, 10)) == 0
