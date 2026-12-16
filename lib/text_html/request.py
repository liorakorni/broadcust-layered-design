"""Start-request validation for the image-to-text-HTML workflow.

Contract (direct Lambda invocation, IAM-authorized, like the layered API):

    {
      "operation": "runImageToTextHtml",
      "trustedCallerContext": {"ownerScope": "...", "allowedImagePrefixes": [...]?},
      "request": {
        "requestId": "unique-id",                     required
        "imageUrl": "https://res.cloudinary.com/...", required (alias: referenceImageUrl)
        "instructions": "...",                        optional, <= 4000 chars
        "extractTextBackgrounds": false               optional, default false
      }
    }

Unknown fields are rejected, as in lib/schemas.StartRequest. Instructions are
extraction guidance only: they are passed to the model as quoted data, never
change the schema, and requests to redesign or rewrite are reported back as a
warning (see `instruction_warnings`).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Optional
from urllib.parse import unquote, urlparse

from pydantic import Field, ValidationError, field_validator, model_validator

import conf
from lib import schemas
from lib.errors import InvalidRequest, Unauthorized


class TextHtmlRequest(schemas.Strict):
    schemaVersion: str = "1.0"
    requestId: str = Field(min_length=1, max_length=128)
    imageUrl: Optional[str] = None
    #: Alias accepted for callers that already send the layered field name.
    referenceImageUrl: Optional[str] = None
    instructions: Optional[str] = Field(default=None, max_length=conf.TEXT_HTML_MAX_INSTRUCTIONS)
    extractTextBackgrounds: bool = False

    @field_validator("requestId")
    @classmethod
    def _request_id(cls, v):
        if not schemas.ASSET_ID.match(v):
            raise ValueError("requestId must be alphanumeric with . _ -")
        return v

    @field_validator("extractTextBackgrounds", mode="before")
    @classmethod
    def _strict_bool(cls, v):
        # "false" as a string would otherwise be truthy in a careless caller.
        if not isinstance(v, bool):
            raise ValueError("extractTextBackgrounds must be a boolean")
        return v

    @field_validator("instructions", mode="before")
    @classmethod
    def _instructions_type(cls, v):
        if v is not None and not isinstance(v, str):
            raise ValueError("instructions must be a string")
        return v

    @model_validator(mode="after")
    def _one_image(self):
        if self.imageUrl and self.referenceImageUrl and self.imageUrl != self.referenceImageUrl:
            raise ValueError("send imageUrl or referenceImageUrl, not two different URLs")
        url = self.imageUrl or self.referenceImageUrl
        if not url:
            raise ValueError("imageUrl is required")
        check_source_url(url)
        self.imageUrl = url
        self.referenceImageUrl = None
        if self.instructions is not None and not self.instructions.strip():
            self.instructions = None
        return self


def check_source_url(url, allowed_prefixes=()):
    """https, an authorized origin, an approved path prefix, no traversal tricks."""
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError("imageUrl must be a string of at most 2048 characters")
    schemas.check_authorized_origin(url)
    parsed = urlparse(url)
    if parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("imageUrl must not carry credentials or a port")
    decoded = unquote(parsed.path)
    if ".." in decoded or "\\" in decoded:
        raise ValueError("imageUrl path is not allowed")
    for prefixes, label in ((conf.TEXT_HTML_SOURCE_PREFIXES, "deployment"),
                            (tuple(allowed_prefixes or ()), "caller")):
        if prefixes and not any(url.startswith(p) for p in prefixes):
            raise ValueError(f"imageUrl is outside the {label}'s approved image paths")
    return url


def parse(payload, caller_context=None):
    """Validate a start request; raise InvalidRequest with a readable message."""
    if not isinstance(payload, dict):
        raise InvalidRequest("Request must be a JSON object.")
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 16 * 1024:
        raise InvalidRequest("Request exceeds 16384 bytes.")
    try:
        request = TextHtmlRequest.model_validate(payload)
    except ValidationError as exc:
        raise InvalidRequest(schemas._first_error(exc)) from exc
    # Tenant asset scope: a trusted caller may restrict a tenant to its own
    # folders. It comes from caller context, never from the request body.
    prefixes = (caller_context or {}).get("allowedImagePrefixes") or ()
    if prefixes:
        if not isinstance(prefixes, list) or not all(isinstance(p, str) and p.startswith("https://") for p in prefixes):
            raise Unauthorized("trustedCallerContext.allowedImagePrefixes must be a list of https prefixes.")
        try:
            check_source_url(request.imageUrl, prefixes)
        except ValueError as exc:
            raise Unauthorized(str(exc)) from exc
    return request


def request_hash(request):
    canonical = json.dumps(request.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


#: Phrases that ask for generation or redesign rather than extraction. The
#: workflow never performs these; it says so instead of silently ignoring them.
_UNSUPPORTED = [
    (re.compile(r"\b(translate|rewrite|rephrase|paraphrase|reword|shorten|summari[sz]e)\b", re.I), "rewriting or translating copy"),
    (re.compile(r"\b(redesign|restyle the image|new (design|layout|background)|generate|create (a|an|new)|add (a |an )?(logo|image|photo|text|slogan|headline))\b", re.I), "redesign or content generation"),
    (re.compile(r"\b(change|replace) (the )?(text|copy|price|phone|headline)\b", re.I), "changing the wording"),
    (re.compile(r"(תרגם|תכתוב מחדש|שכתב|עצב מחדש|צור תמונה|הוסף (לוגו|טקסט|תמונה)|החלף את הטקסט)"), "redesign, rewriting or generation"),
]


def instruction_warnings(instructions):
    """Warnings for instruction parts this workflow will not perform."""
    if not instructions:
        return []
    found = sorted({label for pattern, label in _UNSUPPORTED if pattern.search(instructions)})
    return [
        {
            "code": "INSTRUCTION_NOT_SUPPORTED",
            "severity": "warning",
            "affectedElementIds": [],
            "message": (
                f"The instructions ask for {label}. This workflow only extracts the "
                "existing wording; edit the text in the editor afterwards."
            ),
            "suggestedAction": "Edit the returned text in the Broadcust editor.",
        }
        for label in found
    ]
