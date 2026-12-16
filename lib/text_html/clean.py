"""Remove the extracted lettering from the source image.

The configured image-edit provider (lib/providers/image.py) renders only a few
fixed frames (docs/CONTRACTS.md section 7). Sending it a 1080x1350 post and
resizing what comes back would stretch it. So the source is *letterboxed* into
the provider frame at one uniform scale, the provider edits that, and the same
rectangle is cut back out and scaled back by the same factor - geometry is never
distorted, and the letterbox margin is locked by the mask.

The provider output is then trusted only inside the repaint mask: everything
outside it is the original, byte for byte (lib/edit_mask.preserve_outside). The
alignment of the edit is measured on the pixels the mask kept BEFORE
compositing; a re-composed or shifted edit is refused rather than pasted in.
"""

from __future__ import annotations

import io

from lib import edit_mask
from lib.errors import LayeredDesignError, Stage
from lib.providers import image as image_provider

#: Mean absolute RGB difference (0..255) allowed on the kept pixels between the
#: source and the provider's edit. A masked edit measured at scale 1.00 and a
#: 0.1 px shift (lib/edit_mask.py); a re-composed frame differs by tens of levels.
ALIGNMENT_TOLERANCE = 14.0

#: A text region whose pixels barely changed was almost certainly not erased.
#: This proves failure, never success: a changed region may still hold glyphs.
NO_CHANGE_LEVEL = 3.0

#: A mask repainting more than this share of the image is no longer "lettering
#: only" and is reported, because large repaints are where artwork drifts.
LARGE_EDIT_FRACTION = 0.45


class EditMisaligned(LayeredDesignError):
    stage = Stage.TEXT_CLEAN
    code = "EDIT_MISALIGNED"
    category = "asset-validation"
    retryable = False


def png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def open_rgb(data):
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        img.load()
        return img.convert("RGB")


def repaint_mask(size, regions):
    """An L image, 255 where the provider may repaint.

    `regions` are `{x, y, width, height, pad, radius?}` in source pixels. Text
    regions are padded (outline, shadow, antialiasing); panel regions are their
    exact rounded shape plus a hairline.
    """
    from PIL import Image, ImageDraw

    width, height = size
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    for r in regions:
        pad = int(r.get("pad", 0))
        box = [
            max(0, r["x"] - pad), max(0, r["y"] - pad),
            min(width - 1, r["x"] + r["width"] + pad - 1),
            min(height - 1, r["y"] + r["height"] + pad - 1),
        ]
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        radius = int(r.get("radius", 0))
        if radius:
            draw.rounded_rectangle(box, radius=radius + pad, fill=255)
        else:
            draw.rectangle(box, fill=255)
    return mask


def provider_mask_png(repaint):
    """Provider convention (lib/edit_mask.py): alpha 0 = repaint, 255 = keep."""
    from PIL import Image

    keep = repaint.point(lambda a: 0 if a else 255)
    out = Image.new("RGBA", repaint.size, (0, 0, 0, 255))
    out.putalpha(keep)
    return png(out)


def frame(source_size):
    """The provider frame for a source, and where the source sits inside it."""
    w, h = source_size
    frame_w, frame_h = (int(v) for v in image_provider.generation_size(w, h).split("x"))
    scale = min(frame_w / w, frame_h / h)
    inner_w, inner_h = max(1, round(w * scale)), max(1, round(h * scale))
    left, top = (frame_w - inner_w) // 2, (frame_h - inner_h) // 2
    return {
        "size": (frame_w, frame_h),
        "scale": scale,
        "box": (left, top, left + inner_w, top + inner_h),
    }


def to_frame(img, framing, fill=(127, 127, 127)):
    from PIL import Image

    out = Image.new(img.mode, framing["size"], fill if img.mode == "RGB" else 0)
    left, top, right, bottom = framing["box"]
    out.paste(img.resize((right - left, bottom - top), Image.LANCZOS), (left, top))
    return out


def from_frame(provider_img, framing, source_size):
    """Cut the source rectangle back out of the provider output.

    Refuses an output whose frame is not the one requested: rescaling a
    different aspect would distort, and silently doing so would be claiming a
    faithful reconstruction that is not.
    """
    from PIL import Image

    expected = framing["size"]
    if provider_img.size != expected:
        got = provider_img.size
        if abs((got[0] / got[1]) / (expected[0] / expected[1]) - 1) > 0.005:
            raise EditMisaligned(
                f"The image editor returned a {got[0]}x{got[1]} frame for a "
                f"{expected[0]}x{expected[1]} request; it cannot be aligned with the source."
            )
        # Same aspect, different resolution: one uniform scale, no distortion.
        provider_img = provider_img.resize(expected, Image.LANCZOS)
    return provider_img.crop(framing["box"]).resize(source_size, Image.LANCZOS)


def edit(source_bytes, repaint, prompt, *, operation_id):
    """Run one masked edit. Returns a dict of PNG bytes and measurements.

    Keys: aligned, raw (provider output, untouched), normalized (source frame),
    selected (composited; None when not aligned), mask (source-frame provider
    mask), requestId, alignment, editFraction.
    """
    source = open_rgb(source_bytes)
    framing = frame(source.size)
    framed = to_frame(source, framing)
    framed_repaint = to_frame(repaint, framing)
    result = image_provider.edit(
        prompt,
        png(framed),
        framing["size"][0],
        framing["size"][1],
        transparent=False,
        operation_id=operation_id,
        mask=provider_mask_png(framed_repaint),
    )
    raw = result["bytes"]
    normalized = png(from_frame(open_rgb(raw), framing, source.size))

    mask_png = provider_mask_png(repaint)
    # Measured on what the mask kept, excluding a margin around the repaint area
    # where the composite will feather anyway.
    from PIL import ImageFilter

    guard = repaint.filter(ImageFilter.MaxFilter(_odd(max(3, source.size[0] // 100))))
    alignment = edit_mask.outside_difference(source_bytes_png(source), normalized,
                                             provider_mask_png(guard))
    aligned = alignment <= ALIGNMENT_TOLERANCE
    # A misaligned edit is kept for diagnosis but never composited: pasting a
    # shifted reconstruction into the text regions would misplace the artwork.
    selected = (edit_mask.preserve_outside(source_bytes_png(source), normalized, mask_png)
                if aligned else None)
    histogram = repaint.histogram()
    return {
        "aligned": aligned,
        "raw": raw,
        "normalized": normalized,
        "selected": selected,
        "mask": mask_png,
        "requestId": result.get("requestId"),
        "model": result.get("model"),
        "alignment": round(alignment, 3),
        "editFraction": round(histogram[255] / (sum(histogram) or 1), 5),
        "frame": {"size": list(framing["size"]), "box": list(framing["box"])},
    }


def source_bytes_png(img):
    return png(img)


def _odd(n):
    return n | 1


def region_changes(before_bytes, after_bytes, boxes):
    """Mean absolute difference inside each box, keyed by box id."""
    from PIL import ImageChops, ImageStat

    a, b = open_rgb(before_bytes), open_rgb(after_bytes)
    out = {}
    for box_id, box in boxes.items():
        crop = (box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"])
        diff = ImageChops.difference(a.crop(crop), b.crop(crop))
        out[box_id] = round(sum(ImageStat.Stat(diff).mean) / 3, 3)
    return out
