"""Image-to-text-HTML entry points: a separate workflow beside LayeredDesign.

Two handlers in one module, deployed as two Lambdas (serverless.text-html.yml),
mirroring handler_api.py / handler_stage.py:

  handler_text_html.api    broadcust-image-to-text-html-<stage>-api
      {"operation": "runImageToTextHtml", "request": {...}, "trustedCallerContext": {...}}
      {"operation": "getImageToTextHtmlStatus", "jobId": "...", "trustedCallerContext": {...}}
    Direct invocation only, authorized by IAM; `trustedCallerContext` is trusted
    because only the Broadcust backend may invoke the function. Start returns as
    soon as the job is durable and the workflow is started; processing takes
    minutes and never holds the caller's connection.

  handler_text_html.stage  broadcust-image-to-text-html-<stage>-worker
      {"jobId": "...", "stage": "TEXT_CLEAN"}   (from Step Functions only)

The layered-design API (handler_api.py) and its operations are unchanged.
"""

from __future__ import annotations

import json
import logging
import time

import boto3
from botocore.exceptions import ClientError

import conf
from lib import artifacts, jobs
from lib.errors import (
    Code, InvalidRequest, JobNotFound, LayeredDesignError, Stage, Status, as_error_dict,
)

logging.basicConfig()
log = logging.getLogger("image-to-text-html")
log.setLevel(logging.INFO)

WORKFLOW = "image-to-text-html"
RUN = "runImageToTextHtml"
STATUS = "getImageToTextHtmlStatus"

_sfn = None


def _states():
    global _sfn
    if _sfn is None:
        _sfn = boto3.client("stepfunctions", region_name=conf.AWS_REGION)
    return _sfn


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------


def api(event, context):
    try:
        conf.validate(conf.API_REQUIRED)
        if not isinstance(event, dict):
            raise InvalidRequest("Event must be a JSON object.")
        operation = event.get("operation")
        if operation == RUN:
            return run(event.get("request"), event.get("trustedCallerContext"))
        if operation == STATUS:
            return status(event.get("jobId"), event.get("trustedCallerContext"))
        raise InvalidRequest(f"Missing or unknown operation; expected {RUN} or {STATUS}.")
    except LayeredDesignError as exc:
        return {"success": False, "accepted": False, "error": exc.to_dict()}
    except Exception:
        log.exception("unhandled api error")
        return {"success": False, "accepted": False,
                "error": as_error_dict(None, default_stage=Stage.ACCEPT_REQUEST)}


def run(payload, caller_context):
    from lib.text_html import request as text_request, store

    owner_scope = jobs.resolve_owner_scope(caller_context)
    req = text_request.parse(payload, caller_context)
    request_hash = text_request.request_hash(req)
    job_id, created = jobs.claim_idempotency(owner_scope, req.requestId, request_hash)

    if created or not jobs.job_exists(job_id):
        key = artifacts.artifact_key(job_id, Stage.ACCEPT_REQUEST, 1, "request.json")
        artifacts.put_json(key, req.model_dump(mode="json"), overwrite=True)
        store.create_job(job_id, owner_scope, request_hash, key, req)

    _ensure_execution(job_id)
    log.info(json.dumps({"jobId": job_id, "created": created, "op": RUN}))
    response = {"success": True, "accepted": True, "jobId": job_id, "status": Status.QUEUED,
                "pipelineVersion": conf.TEXT_HTML_PIPELINE_VERSION}
    warnings = text_request.instruction_warnings(req.instructions)
    if warnings:
        response["warnings"] = warnings
    return response


def _ensure_execution(job_id):
    """Exactly one execution per job, reconciled after a crash (as handler_api)."""
    name = jobs.execution_name(job_id)
    try:
        arn = _states().start_execution(
            stateMachineArn=conf.WORKFLOW_ARN, name=name,
            input=json.dumps({"jobId": job_id}),
        )["executionArn"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ExecutionAlreadyExists":
            raise
        parts = conf.WORKFLOW_ARN.split(":")
        arn = f"arn:aws:states:{parts[3]}:{parts[4]}:execution:{parts[-1]}:{name}"
    jobs.attach_execution(job_id, arn)
    return arn


def status(job_id, caller_context):
    owner_scope = jobs.resolve_owner_scope(caller_context)
    if not job_id or not isinstance(job_id, str):
        raise InvalidRequest("Missing jobId.")
    item = jobs.get_job(job_id, owner_scope)
    if item.get("workflow") != WORKFLOW:
        # Indistinguishable from an unknown job, like another owner's job.
        raise JobNotFound(f"Job {job_id} was not found.")

    state = item.get("status", Status.QUEUED)
    response = {"success": True, "jobId": job_id, "status": state,
                "pipelineVersion": item.get("pipelineVersion"),
                "updatedAt": item.get("updatedAt")}
    if state == Status.FAILED:
        response["error"] = item.get("error") or {
            "stage": item.get("stage"), "code": Code.INTERNAL,
            "message": "The job failed.", "retryable": False}
        return response
    if state in Status.DELIVERED:
        try:
            stored = artifacts.get_json(job_id, item["resultKey"])
        except Exception:  # noqa: BLE001 - reported as an integrity fault below
            stored = None
        if not isinstance(stored, dict) or not (stored.get("result") or {}).get("html"):
            response["status"] = Status.FAILED
            response["error"] = {"stage": Stage.TEXT_FINALIZE, "code": Code.INTERNAL,
                                 "message": "The job is recorded as finished but its result could not be read.",
                                 "retryable": False}
            return response
        response["result"] = stored["result"]
        response["outcome"] = item.get("outcome")
        return response
    # Real stage names, never a fabricated percentage.
    response["stage"] = item.get("stage")
    return response


# --------------------------------------------------------------------------
# Worker
# --------------------------------------------------------------------------


def stage(event, context):
    from lib.text_html import stages

    started = time.monotonic()
    job_id = event.get("jobId")
    name = event.get("stage")

    if event.get("recordFailure"):
        error = stages.failure_error(event.get("failure"))
        try:
            error["stage"] = jobs.get_job_unscoped(job_id).get("stage") or error["stage"]
        except LayeredDesignError:
            pass
        jobs.mark_failed(job_id, error)
        return {"ok": True, "stage": Stage.TEXT_FINALIZE, "artifacts": {"error": error["code"]}}

    handlers = {
        Stage.TEXT_INGEST: stages.ingest,
        Stage.TEXT_TRANSCRIBE: stages.transcribe,
        Stage.TEXT_CLEAN: stages.clean_stage,
        Stage.TEXT_BUILD: stages.build,
        Stage.TEXT_RENDER: stages.render_stage,
        Stage.TEXT_REVIEW: stages.review_stage,
    }
    try:
        conf.validate(conf.STAGE_REQUIRED)
        if name == Stage.TEXT_FINALIZE:
            result = stages.finalize(job_id, event.get("failure"))
        elif name in handlers:
            result = handlers[name](job_id)
        else:
            raise InvalidRequest(f"Unknown stage {name!r}.")
    except LayeredDesignError as exc:
        _log(job_id, name, started, exc.code)
        raise
    except Exception:
        # Never surface a raw exception message: it can carry provider payloads.
        log.exception("stage failed jobId=%s stage=%s", job_id, name)
        _log(job_id, name, started, Code.INTERNAL)
        raise LayeredDesignError("Internal error.", stage=name, code=Code.INTERNAL)
    _log(job_id, name, started)
    return {"ok": True, "stage": name, "artifacts": result}


def _log(job_id, name, started, error=None):
    log.info(json.dumps({"jobId": job_id, "stage": name, "error": error,
                         "durationMs": int((time.monotonic() - started) * 1000)}))
