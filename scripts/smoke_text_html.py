"""Deployment smoke test (and optional end-to-end run) for image-to-text-HTML.

    python scripts/smoke_text_html.py --stage dev
        Invokes the deployed API with requests that must be REJECTED (no paid call
        is made): unknown operation, missing caller context, unapproved host,
        unknown job. Proves the function is deployed, configured and validating.

    python scripts/smoke_text_html.py --stage dev --image-url https://res.cloudinary.com/...
        Additionally starts one real job (paid: one vision transcription, one image
        edit, one vision review, possibly one correction) and polls status with
        bounded backoff until it is terminal. Use only an authorized sample image.

Uses the default AWS credentials/profile. Prints no secrets and no signed URLs.
"""

from __future__ import annotations

import argparse
import json
import time
import uuid

import boto3


def invoke(client, name, payload):
    response = client.invoke(FunctionName=name, Payload=json.dumps(payload).encode("utf-8"))
    body = json.loads(response["Payload"].read())
    if response.get("FunctionError"):
        raise SystemExit(f"function error: {body.get('errorType')}: {body.get('errorMessage')}")
    return body


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", default="dev")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--owner-scope", default="smoke-test")
    parser.add_argument("--image-url")
    parser.add_argument("--instructions", default="")
    parser.add_argument("--extract-text-backgrounds", action="store_true")
    parser.add_argument("--max-minutes", type=float, default=20)
    args = parser.parse_args()

    name = f"broadcust-image-to-text-html-{args.stage}-api"
    client = boto3.client("lambda", region_name=args.region)
    caller = {"ownerScope": args.owner_scope}

    checks = [
        ("unknown operation", {"operation": "nope"}, "INVALID_REQUEST"),
        ("no caller context", {"operation": "runImageToTextHtml",
                               "request": {"requestId": "s1", "imageUrl": "https://res.cloudinary.com/x.png"}},
         "UNAUTHORIZED"),
        ("unapproved host", {"operation": "runImageToTextHtml", "trustedCallerContext": caller,
                             "request": {"requestId": "s2", "imageUrl": "https://example.com/x.png"}},
         "INVALID_REQUEST"),
        ("unknown job", {"operation": "getImageToTextHtmlStatus", "trustedCallerContext": caller,
                         "jobId": "0" * 32}, "JOB_NOT_FOUND"),
    ]
    for label, payload, code in checks:
        body = invoke(client, name, payload)
        got = (body.get("error") or {}).get("code")
        print(f"{'PASS' if got == code else 'FAIL'}  {label}: expected {code}, got {got}")
        if got != code:
            raise SystemExit(1)

    if not args.image_url:
        print("smoke test passed (no paid call made)")
        return

    request = {"requestId": f"smoke-{uuid.uuid4().hex[:12]}", "imageUrl": args.image_url,
               "extractTextBackgrounds": args.extract_text_backgrounds}
    if args.instructions:
        request["instructions"] = args.instructions
    started = invoke(client, name, {"operation": "runImageToTextHtml", "request": request,
                                    "trustedCallerContext": caller})
    print("start:", json.dumps({k: started.get(k) for k in ("success", "accepted", "jobId", "status", "error")}))
    if not started.get("accepted"):
        raise SystemExit(1)
    deadline, delay = time.time() + args.max_minutes * 60, 5
    while time.time() < deadline:
        time.sleep(delay)
        delay = min(30, delay * 1.5)
        status = invoke(client, name, {"operation": "getImageToTextHtmlStatus",
                                       "jobId": started["jobId"], "trustedCallerContext": caller})
        print("status:", status.get("status"), status.get("stage") or "")
        if status.get("status") in ("SUCCEEDED", "SUCCEEDED_WITH_WARNINGS", "FAILED"):
            result = status.get("result") or {}
            summary = {
                "status": status["status"], "error": status.get("error"),
                "backgroundUrl": result.get("backgroundUrl"), "previewUrl": result.get("previewUrl"),
                "size": [result.get("width"), result.get("height")],
                "textLayers": len(result.get("textLayers") or []),
                "textBackgrounds": len(result.get("textBackgrounds") or []),
                "needsReview": result.get("needsReview"), "publishReady": result.get("publishReady"),
                "stopReason": result.get("stopReason"),
                "warnings": [(w["code"], w["severity"]) for w in result.get("warnings") or []],
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            if result.get("html"):
                path = f"text-html-{started['jobId']}.html"
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(result["html"])
                print("html written to", path)
            return
    raise SystemExit("job did not finish within the time limit")


if __name__ == "__main__":
    main()
