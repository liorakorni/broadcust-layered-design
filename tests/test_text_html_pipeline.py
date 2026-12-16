"""End-to-end workflow with faked providers: statuses, repair limits, selection.

Proves orchestration and contracts only. Visual fidelity and real text removal
are NOT established by these tests (see tests/text_html_support.py).
"""

import json

import pytest

from lib.errors import ProviderError, Status
from tests import text_html_support as t


def run(h, request=None):
    started = h.start(request)
    assert started["success"] and started["accepted"], started
    path = h.run_workflow(started["jobId"])
    return started["jobId"], path, h.status(started["jobId"])


def test_happy_path_returns_editable_html(monkeypatch):
    h = t.Harness(monkeypatch)
    job_id, path, status = run(h)
    assert path == ["TEXT_INGEST", "TEXT_TRANSCRIBE", "TEXT_CLEAN", "TEXT_BUILD",
                    "TEXT_RENDER", "TEXT_REVIEW", "TEXT_FINALIZE"]
    # Review found nothing; the logo lettering and font substitution are "info".
    assert status["status"] == Status.SUCCEEDED
    result = status["result"]
    assert result["publishReady"] is True and result["stopReason"] == "APPROVED"
    assert result["width"] == t.W and result["height"] == t.H
    assert result["backgroundUrl"] in result["html"]
    assert result["backgroundUrl"].endswith("background-c1.png")
    assert result["previewUrl"].endswith("preview-r1.png")
    assert [l["elementId"] for l in result["textLayers"]] == ["text-1001", "text-1002", "text-1003"]
    assert result["textLayers"][2]["direction"] == "ltr"
    assert status["pipelineVersion"] == "text-only-v1"
    # The original, the raw provider output and the cleaned image are kept separately.
    keys = result["artifacts"]
    assert len({keys["originalKey"], keys["providerOutputKey"], keys["cleanedKey"]}) == 3
    # One image edit, two vision calls, all with detail="original".
    assert len(h.editor.calls) == 1
    assert [c["schema"] for c in h.vision.calls] == ["text_transcription_v1", "text_html_review_v1"]
    assert h.vision.calls[1]["images"] == 3


def test_uncertain_kept_lettering_needs_review(monkeypatch):
    doc = t.transcription()
    doc["preservedLettering"][0]["reason"] = "uncertain"
    h = t.Harness(monkeypatch, vision_fake=t.FakeVision(doc))
    _, _, status = run(h)
    assert status["status"] == Status.SUCCEEDED_WITH_WARNINGS
    assert status["result"]["needsReview"] is True and status["result"]["publishReady"] is False


def test_residual_text_gets_exactly_one_image_correction(monkeypatch):
    residual = t.good_verdict(residualLettering=[{"text": "מבצע", **t.TITLE_BOX}])
    h = t.Harness(monkeypatch, vision_fake=t.FakeVision(verdicts=[residual, residual, residual]))
    job_id, path, status = run(h)
    assert path.count("TEXT_CLEAN") == 2 and len(h.editor.calls) == 2
    assert "lettering or damage remains in the masked areas" in h.editor.calls[1]["prompt"]
    result = status["result"]
    assert status["status"] == Status.SUCCEEDED_WITH_WARNINGS
    assert result["publishReady"] is False and result["needsReview"] is True
    assert result["stopReason"] == "CORRECTION_EXHAUSTED"
    assert any(w["code"] == "RESIDUAL_TEXT" for w in result["warnings"])
    assert h.job(job_id)["imageCorrections"] == 1


def test_layout_findings_get_at_most_two_html_rounds_without_image_calls(monkeypatch):
    off = t.good_verdict()
    off["blocks"][0].update(positionOk=False, dx=12, dy=-6, note="too far left")
    h = t.Harness(monkeypatch, vision_fake=t.FakeVision(verdicts=[off, off, off, off]))
    job_id, path, status = run(h)
    assert path.count("TEXT_BUILD") == 3                 # initial + two rounds
    assert len(h.editor.calls) == 1                      # no image generation for layout
    assert h.job(job_id)["htmlCorrections"] == 2
    result = status["result"]
    assert result["stopReason"] == "CORRECTION_EXHAUSTED"
    assert result["selectedRevision"] == 3
    title = result["textLayers"][0]
    assert title["x"] == t.TITLE_BOX["x"] + 24 and title["y"] == t.TITLE_BOX["y"] - 12


def test_html_fix_that_succeeds_is_selected_coherently(monkeypatch):
    off = t.good_verdict()
    off["blocks"][1].update(positionOk=False, dy=10, note="low")
    h = t.Harness(monkeypatch, vision_fake=t.FakeVision(verdicts=[off, t.good_verdict()]))
    job_id, _, status = run(h)
    result = status["result"]
    assert result["selectedRevision"] == 2 and result["stopReason"] == "APPROVED"
    # HTML, preview, background and layers all come from revision 2.
    candidate = h.job(job_id)["candidates"]["2"]
    assert h.object(candidate["htmlKey"]).decode("utf-8") == result["html"]
    assert result["previewUrl"].endswith("preview-r2.png")
    assert result["textLayers"][1]["y"] == t.CTA_TEXT["y"] + 10
    assert json.dumps(result["artifacts"]["htmlKey"]).count("TEXT_BUILD/2/") == 1


def test_extracted_text_backgrounds_are_not_duplicated(monkeypatch):
    h = t.Harness(monkeypatch)
    _, _, status = run(h, {"requestId": "r-bg", "imageUrl": t.URL, "extractTextBackgrounds": True})
    result = status["result"]
    assert len(result["textBackgrounds"]) == 1
    bg = result["textBackgrounds"][0]
    assert bg["forTextId"] == "block-2" and result["textLayers"][1]["backgroundElementId"] == bg["elementId"]
    assert 'data-shape="panel"' in result["html"]
    # The panel was in the removal mask, so the image no longer carries it.
    assert "flat text-background panels" in h.editor.calls[0]["prompt"]
    from PIL import Image
    import io
    cleaned = Image.open(io.BytesIO(h.object(result["artifacts"]["cleanedKey"]))).convert("RGB")
    centre = (t.CTA_PANEL["x"] + 240, t.CTA_PANEL["y"] + 60)
    assert cleaned.getpixel(centre) != (255, 212, 59)


def test_no_text_returns_original_as_background_with_warning(monkeypatch):
    doc = t.transcription()
    doc["blocks"] = []
    h = t.Harness(monkeypatch, source=t.source_image(text=False),
                  vision_fake=t.FakeVision(doc, verdicts=[t.good_verdict(blocks=())]))
    _, _, status = run(h)
    assert status["status"] == Status.SUCCEEDED_WITH_WARNINGS
    assert status["result"]["textLayers"] == []
    assert any(w["code"] == "NO_EDITABLE_TEXT" for w in status["result"]["warnings"])
    assert h.editor.calls == []


def test_provider_failure_before_any_candidate_fails_the_job(monkeypatch):
    h = t.Harness(monkeypatch, editor="error")
    job_id, path, status = run(h)
    assert status["status"] == Status.FAILED
    assert status["error"]["code"] == "PROVIDER_ERROR" and status["error"]["stage"] == "TEXT_CLEAN"
    assert "result" not in status


def test_misaligned_edit_retries_once_then_fails_without_original_underneath(monkeypatch):
    h = t.Harness(monkeypatch, editor="shift")
    job_id, path, status = run(h)
    assert len(h.editor.calls) == 2                      # one bounded correction
    assert status["status"] == Status.FAILED and status["error"]["code"] == "EDIT_MISALIGNED"


def test_misaligned_first_edit_recovers_on_the_correction(monkeypatch):
    h = t.Harness(monkeypatch, editor=t.FakeImageEditor(["shift", "good"]))
    _, path, status = run(h)
    assert status["status"] in Status.DELIVERED
    assert status["result"]["backgroundUrl"].endswith("background-c2.png")


def test_failure_after_usable_candidate_delivers_it_with_warnings(monkeypatch):
    off = t.good_verdict()
    off["blocks"][0].update(positionOk=False, dx=5)
    h = t.Harness(monkeypatch, vision_fake=t.FakeVision(
        verdicts=[off, ProviderError("Vision provider error.")]))
    _, path, status = run(h)
    result = status["result"]
    assert status["status"] == Status.SUCCEEDED_WITH_WARNINGS
    assert result["stopReason"] == "PROVIDER_ERROR"
    assert result["selectedRevision"] == 1               # the reviewed one, not the unreviewed 2
    assert any(w["code"] == "LATER_STAGE_FAILED" for w in result["warnings"])
    assert result["publishReady"] is False


def test_storage_failure_is_reported(monkeypatch):
    h = t.Harness(monkeypatch, media_fail=True)
    _, _, status = run(h)
    assert status["status"] == Status.FAILED
    assert status["error"]["code"] == "MEDIA_DELIVERY_UNAVAILABLE"


def test_transcription_failure_fails_cleanly(monkeypatch):
    h = t.Harness(monkeypatch, vision_fake=t.FakeVision(ProviderError("Vision provider error.")))
    _, _, status = run(h)
    assert status["status"] == Status.FAILED and status["error"]["stage"] == "TEXT_TRANSCRIBE"


# --- job plane ---------------------------------------------------------------


def test_start_is_idempotent_and_owner_scoped(monkeypatch):
    h = t.Harness(monkeypatch)
    first, second = h.start(), h.start()
    assert first["jobId"] == second["jobId"] and len(h.sfn.started) == 1
    conflict = h.start({"requestId": "req-1", "imageUrl": t.URL, "extractTextBackgrounds": True})
    assert conflict["success"] is False and conflict["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    other = h.status(first["jobId"], {"ownerScope": "tenant-b"})
    assert other["success"] is False and other["error"]["code"] == "JOB_NOT_FOUND"


def test_progress_reports_real_stage(monkeypatch):
    h = t.Harness(monkeypatch)
    job_id = h.start()["jobId"]
    import handler_text_html
    handler_text_html.stage({"jobId": job_id, "stage": "TEXT_INGEST"}, None)
    progress = h.status(job_id)
    assert progress["status"] == Status.RUNNING and progress["stage"] == "TEXT_INGEST"
    assert "result" not in progress


def test_requires_trusted_context_and_operation(monkeypatch):
    h = t.Harness(monkeypatch)
    assert h.start(caller=None)["error"]["code"] == "UNAUTHORIZED"
    import handler_text_html
    assert handler_text_html.api({"operation": "runLayeredDesign"}, None)["error"]["code"] == "INVALID_REQUEST"


def test_layered_jobs_are_not_visible_through_this_api(monkeypatch):
    h = t.Harness(monkeypatch)
    from lib import jobs
    owner = jobs.resolve_owner_scope(t.CALLER)
    h.table.items["JOB#layered1"] = {"pk": "JOB#layered1", "jobId": "layered1", "ownerScope": owner,
                                     "status": "SUCCEEDED"}
    assert h.status("layered1")["error"]["code"] == "JOB_NOT_FOUND"


def test_workflow_definition_is_bounded_and_caught():
    with open("workflow-text-html.asl.json", encoding="utf-8") as fh:
        asl = json.load(fh)
    from lib.errors import Stage
    for name, state in asl["States"].items():
        if state["Type"] == "Task":
            assert state["Parameters"]["stage"] in Stage.TEXT_HTML_PIPELINE, name
            assert state.get("Catch"), f"{name} has no Catch"
            for retry in state.get("Retry", []):
                assert "ProviderOutcomeUnknown" not in retry["ErrorEquals"]
                assert retry["MaxAttempts"] <= 2
    assert asl["TimeoutSeconds"] <= 1800
