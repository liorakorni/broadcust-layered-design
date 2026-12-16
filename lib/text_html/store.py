"""Job record for the image-to-text-HTML workflow.

Same table conventions as lib/jobs.py (pk `JOB#<id>`, caller-scoped idempotency
claims, owner scope, conditional counters, Decimal-safe writes) - and the same
functions wherever they fit. Only the record's own attributes differ.
"""

from __future__ import annotations

from lib import jobs
from lib.errors import Status

import conf


def create_job(job_id, owner_scope, request_hash, request_key, request):
    jobs._put(Item={
        "pk": f"JOB#{job_id}",
        "jobId": job_id,
        "workflow": "image-to-text-html",
        "pipelineVersion": conf.TEXT_HTML_PIPELINE_VERSION,
        "ownerScope": owner_scope,
        "status": Status.QUEUED,
        "stage": None,
        "requestHash": request_hash,
        "requestKey": request_key,
        "extractTextBackgrounds": bool(request.extractTextBackgrounds),
        "artifacts": {},
        "attempts": {},
        "candidates": {},
        "revision": 0,
        "cleanAttempts": 0,
        "imageCorrections": 0,
        "htmlCorrections": 0,
        "createdAt": jobs._now(),
        "updatedAt": jobs._now(),
        "expiresAt": jobs._ttl(),
    })


def set_fields(job_id, **fields):
    """SET top-level attributes in one write."""
    names, values, parts = {}, {":now": jobs._now()}, ["updatedAt = :now"]
    for i, (name, value) in enumerate(fields.items()):
        names[f"#f{i}"] = name
        values[f":v{i}"] = value
        parts.append(f"#f{i} = :v{i}")
    jobs._update(
        Key={"pk": f"JOB#{job_id}"},
        UpdateExpression="SET " + ", ".join(parts),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def record_candidate(job_id, revision, record):
    """One candidate revision: HTML, background, render and review together."""
    jobs._update(
        Key={"pk": f"JOB#{job_id}"},
        UpdateExpression="SET candidates.#rev = :c, updatedAt = :now",
        ExpressionAttributeNames={"#rev": str(revision)},
        ExpressionAttributeValues={":c": record, ":now": jobs._now()},
    )


def next_counter(job, field):
    return int(job.get(field) or 0) + 1


def mark_delivered(job_id, status, result_key, outcome):
    """Terminal SUCCEEDED / SUCCEEDED_WITH_WARNINGS; the result is already durable."""
    jobs._update(
        Key={"pk": f"JOB#{job_id}"},
        UpdateExpression=(
            "SET #s = :s, resultKey = :rk, outcome = :o, stage = :stage, updatedAt = :now "
            "REMOVE expiresAt"
        ),
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":s": status, ":rk": result_key, ":o": outcome,
            ":stage": "TEXT_FINALIZE", ":now": jobs._now(),
        },
    )
