"""Shared fakes for the image-to-text-HTML tests.

Boundaries replaced: the vision model, the image-edit provider, Cloudinary, the
source fetch and Chromium. Everything between them - masks, framing, alignment
measurement, compositing, scene validation, the real HTML builder, candidate
selection and the job record - is the production code.

These fakes prove plumbing and contracts. They do NOT establish visual fidelity
or real text removal; that needs the real provider and the real editor.
"""

from __future__ import annotations

import io
import json

from PIL import Image, ImageDraw

import handler_text_html
from lib import artifacts, jobs, media, reference
from lib import render as renderer
from lib.providers import image as image_provider
from lib.providers import vision
from tests.fakes import FakeS3, FakeStepFunctions, FakeTable

CALLER = {"ownerScope": "tenant-a"}
URL = "https://res.cloudinary.com/broadcust/image/upload/v1/post.png"

#: Synthetic finished post: 1080x1350 (4:5), so the provider frame (1024x1536)
#: differs in aspect and letterboxing is exercised.
W, H = 1080, 1350
TITLE_BOX = {"x": 140, "y": 120, "width": 800, "height": 140}
PHONE_BOX = {"x": 340, "y": 1180, "width": 400, "height": 60}
CTA_PANEL = {"x": 300, "y": 980, "width": 480, "height": 120}
CTA_TEXT = {"x": 360, "y": 1005, "width": 360, "height": 70}
PHOTO_BOX = (200, 360, 880, 900)
BG = (20, 40, 90)


def png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _ink(draw, box, color):
    """Stand-in lettering: stripes inside the box (fonts are not needed)."""
    for i in range(box["x"] + 10, box["x"] + box["width"] - 10, 24):
        draw.rectangle([i, box["y"] + 10, i + 12, box["y"] + box["height"] - 10], fill=color)


def source_image(text=True):
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle(PHOTO_BOX, fill=(200, 150, 90))           # "photograph"
    draw.ellipse([450, 500, 630, 680], fill=(240, 220, 200))  # "face"
    draw.rounded_rectangle([CTA_PANEL["x"], CTA_PANEL["y"],
                            CTA_PANEL["x"] + CTA_PANEL["width"], CTA_PANEL["y"] + CTA_PANEL["height"]],
                           radius=60, fill=(255, 212, 59))
    if text:
        _ink(draw, TITLE_BOX, (255, 255, 255))
        _ink(draw, PHONE_BOX, (255, 255, 255))
        _ink(draw, CTA_TEXT, (10, 10, 10))
    return img


def block(id_, text, box, role, direction, align, color="#FFFFFF", size=64, background=None):
    return {
        "id": id_, "text": text, "semanticRole": role, **box,
        "fontSizePx": size, "fontWeight": 700, "color": color, "align": align,
        "direction": direction, "lineHeight": 1.1, "lineCount": text.count("\n") + 1,
        "letterSpacingPx": 0, "outlineColor": None, "outlineWidthPx": 0,
        "hasShadow": False, "rotationDeg": 0, "sourceFont": "bold Hebrew sans",
        "confidence": 0.95,
        "background": background or {"kind": "none", "color": None, "x": None, "y": None,
                                      "width": None, "height": None, "radius": None},
    }


def transcription(cta_background="pill"):
    bg = {"kind": cta_background, "color": "#FFD43B", **CTA_PANEL, "radius": 60}
    if cta_background in ("none", "complex"):
        bg = {"kind": cta_background, "color": None, "x": None, "y": None,
              "width": None, "height": None, "radius": None}
    return {
        "imageWidth": W, "imageHeight": H,
        "blocks": [
            block("t1", "מבצע חורף <גדול> & \"חם\"", TITLE_BOX, "headline", "rtl", "right", size=72),
            block("t2", "להזמנה עכשיו", CTA_TEXT, "cta", "rtl", "center", color="#0A0A0A", size=48,
                  background=bg),
            block("t3", "050-123-4567 | www.example.co.il", PHONE_BOX, "phone", "ltr", "center", size=32),
        ],
        "preservedLettering": [{"text": "ACME", "reason": "logo", "x": 40, "y": 40, "width": 80, "height": 40}],
        "instructionConflicts": [],
        "notes": [],
    }


def good_verdict(blocks=("block-1", "block-2", "block-3"), **over):
    verdict = {
        "blocks": [{"id": b, "present": True, "textMatches": True, "displayOk": True,
                    "positionOk": True, "dx": 0, "dy": 0, "widthScale": 1.0, "fontScale": 1.0,
                    "lineBreaksOk": True, "note": ""} for b in blocks],
        "missingText": [], "residualLettering": [], "artworkDamage": [],
        "duplicatedBackgrounds": [], "hebrewOk": True, "ltrRunsOk": True, "summary": "ok",
    }
    verdict.update(over)
    return verdict


class FakeImageEditor:
    """Repaints the masked pixels with the flat background colour.

    mode: "good" (aligned edit), "shift" (re-composed: whole frame shifted),
    "wrong-aspect" (returns a frame of another shape), "error" (provider error).
    The unmasked pixels are changed slightly too, as a real provider does - the
    composite must discard them.
    """

    def __init__(self, mode="good"):
        self.modes = [mode] if isinstance(mode, str) else list(mode)
        self.calls = []

    def __call__(self, prompt, source_bytes, width, height, *, transparent=False,
                 operation_id=None, mask=None, **_):
        mode = self.modes[min(len(self.calls), len(self.modes) - 1)]
        self.calls.append({"prompt": prompt, "size": (width, height), "mask": mask, "mode": mode})
        if mode == "error":
            from lib.errors import ProviderError
            raise ProviderError("Image provider error.")
        src = Image.open(io.BytesIO(source_bytes)).convert("RGB")
        assert src.size == (width, height), "the provider must receive its own frame"
        keep = Image.open(io.BytesIO(mask)).convert("RGBA").getchannel("A")
        repaint = keep.point(lambda a: 255 if a < 128 else 0)
        out = Image.composite(Image.new("RGB", src.size, BG), src, repaint)
        # Provider noise outside the mask (must not survive compositing).
        out = Image.eval(out, lambda v: min(255, v + 2))
        if mode == "shift":
            shifted = Image.new("RGB", out.size, BG)
            shifted.paste(out, (60, 45))
            out = shifted
        if mode == "wrong-aspect":
            out = out.resize((1024, 1024))
        return {"bytes": png(out), "mimeType": "image/png", "requestId": f"req-{len(self.calls)}",
                "model": "fake-image"}


class FakeVision:
    def __init__(self, transcription_doc=None, verdicts=None):
        self.transcription = transcription_doc if transcription_doc is not None else transcription()
        self.verdicts = list(verdicts or [good_verdict()])
        self.calls = []

    def __call__(self, prompt, images=(), *, schema, schema_name, model=None,
                 operation_id=None, detail="original"):
        self.calls.append({"schema": schema_name, "images": len(images), "detail": detail,
                           "prompt": prompt})
        assert detail == "original"
        if schema_name == "text_transcription_v1":
            if isinstance(self.transcription, Exception):
                raise self.transcription
            return json.loads(json.dumps(self.transcription))
        if schema_name == "text_html_review_v1":
            index = sum(1 for c in self.calls if c["schema"] == schema_name) - 1
            verdict = self.verdicts[min(index, len(self.verdicts) - 1)]
            if isinstance(verdict, Exception):
                raise verdict
            return json.loads(json.dumps(verdict))
        raise AssertionError(schema_name)


class FakeRenderer:
    def __init__(self, problems=None):
        self.problems = list(problems or [])
        self.rendered = []

    def render(self, html, canvas, scene):
        self.rendered.append(html)
        native = Image.new("RGB", (canvas["width"], canvas["height"]), (1, 2, 3))
        problems = self.problems.pop(0) if self.problems else []
        return {"native": png(native), "feed": png(native.resize((360, 450))),
                "checks": {"problems": problems, "rects": {},
                           "textLayers": len(scene["textLayers"]),
                           "decorations": len(scene.get("shapeLayers") or []), "images": 1,
                           "performed": ["imagesDecoded", "fontsResolved", "textFit"]}}

    def fit(self, html, canvas):
        return {}


class Harness:
    def __init__(self, monkeypatch, *, editor="good", vision_fake=None, renderer_fake=None,
                 source=None, media_fail=False):
        self.table, self.sfn, self.s3 = FakeTable(), FakeStepFunctions(), FakeS3()
        monkeypatch.setattr(jobs, "_tbl", lambda: self.table)
        monkeypatch.setattr(handler_text_html, "_states", lambda: self.sfn)
        monkeypatch.setattr(artifacts, "_client", lambda: self.s3)
        self.editor = editor if isinstance(editor, FakeImageEditor) else FakeImageEditor(editor)
        monkeypatch.setattr(image_provider, "edit", self.editor)
        self.vision = vision_fake or FakeVision()
        monkeypatch.setattr(vision, "analyze", self.vision)
        self.renderer = renderer_fake or FakeRenderer()
        monkeypatch.setattr(renderer, "render", self.renderer.render)
        monkeypatch.setattr(renderer, "fit_text_layers", self.renderer.fit)
        self.published = []

        def publish(data, *, job_id, asset_id):
            if media_fail:
                from lib.errors import MediaDeliveryUnavailable
                raise MediaDeliveryUnavailable(f"Could not publish asset {asset_id!r} to stable media.")
            self.published.append(asset_id)
            return {"url": f"https://res.cloudinary.com/test/{job_id}/{asset_id}.png",
                    "publicId": f"x/{job_id}/{asset_id}", "bytes": len(data)}

        monkeypatch.setattr(media, "publish", publish)
        data = png(source if source is not None else source_image())
        self.source_bytes = data
        monkeypatch.setattr(reference, "fetch", lambda url, max_bytes=None: reference.decode(data))

    def start(self, request=None, caller=CALLER):
        req = {"requestId": "req-1", "imageUrl": URL} if request is None else request
        return handler_text_html.api(
            {"operation": "runImageToTextHtml", "request": req, "trustedCallerContext": caller}, None)

    def status(self, job_id, caller=CALLER):
        return handler_text_html.api(
            {"operation": "getImageToTextHtmlStatus", "jobId": job_id, "trustedCallerContext": caller}, None)

    def run_workflow(self, job_id, max_steps=40):
        """Drive the worker exactly as workflow-text-html.asl.json routes it."""
        routes = {"TEXT_INGEST": {"TRANSCRIBE": "TEXT_TRANSCRIBE"},
                  "TEXT_TRANSCRIBE": {"CLEAN": "TEXT_CLEAN"},
                  "TEXT_CLEAN": {"BUILD": "TEXT_BUILD", "CLEAN": "TEXT_CLEAN"},
                  "TEXT_BUILD": {"RENDER": "TEXT_RENDER"},
                  "TEXT_RENDER": {"REVIEW": "TEXT_REVIEW"},
                  "TEXT_REVIEW": {"CLEAN": "TEXT_CLEAN", "BUILD": "TEXT_BUILD"}}
        stage, path = "TEXT_INGEST", []
        for _ in range(max_steps):
            path.append(stage)
            try:
                out = handler_text_html.stage({"jobId": job_id, "stage": stage}, None)
            except Exception as exc:  # noqa: BLE001 - the workflow's Catch
                failure = {"Error": type(exc).__name__,
                           "Cause": json.dumps({"errorMessage": getattr(exc, "message", str(exc)),
                                                "errorType": type(exc).__name__})}
                path.append("FINALIZE_AFTER_FAILURE")
                try:
                    handler_text_html.stage({"jobId": job_id, "stage": "TEXT_FINALIZE",
                                             "failure": failure}, None)
                except Exception:  # noqa: BLE001
                    handler_text_html.stage({"jobId": job_id, "stage": "TEXT_FINALIZE",
                                             "recordFailure": True, "failure": failure}, None)
                return path
            nxt = out["artifacts"]["next"]
            stage = routes.get(stage, {}).get(nxt)
            if stage is None:
                path.append("TEXT_FINALIZE")
                handler_text_html.stage({"jobId": job_id, "stage": "TEXT_FINALIZE"}, None)
                return path
        raise AssertionError(f"workflow did not terminate: {path}")

    def job(self, job_id):
        return jobs.plain(self.table.items[f"JOB#{job_id}"])

    def object(self, key):
        return self.s3.objects[key]
