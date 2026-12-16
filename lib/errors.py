"""Stage names, error codes and the single error shape used across the service.

Every failure anywhere in the service — API validation, a stage, a provider — is
reported as the same object, because SPEC sections 2.3, 2.6 and 4 all consume it:

    {"stage": "...", "code": "...", "message": "...", "retryable": bool}

Nothing else may invent an error shape. Import from here.
"""

from __future__ import annotations


class Stage:
    """Workflow stage names, in execution order.

    These strings are reported to callers as real progress (SPEC section 2.4
    forbids fabricated percentages), used in artifact keys, and matched by the
    Step Functions definition. They are part of the public contract.
    """

    ACCEPT_REQUEST = "ACCEPT_REQUEST"
    PREFLIGHT = "PREFLIGHT"
    PREPARE_COPY = "PREPARE_COPY"
    ANALYZE_REFERENCE = "ANALYZE_REFERENCE"
    CONCEPT = "CONCEPT"
    REVIEW_CONCEPT = "REVIEW_CONCEPT"
    EXTRACT_SCENE = "EXTRACT_SCENE"
    CLEAN_PHOTO = "CLEAN_PHOTO"
    DECORATION_OVERLAY = "DECORATION_OVERLAY"
    INDEPENDENT_ASSETS = "INDEPENDENT_ASSETS"
    VALIDATE_ASSETS = "VALIDATE_ASSETS"
    ASSEMBLE = "ASSEMBLE"
    RENDER = "RENDER"
    REVIEW = "REVIEW"
    FINALIZE = "FINALIZE"
    # Layout-first flow (a feature flag). They replace CONCEPT through
    # DECORATION_OVERLAY for a job started with designFlow "layout-first".
    PLAN_LAYOUT = "PLAN_LAYOUT"
    GENERATE_PHOTO = "GENERATE_PHOTO"
    # Reconstruction from an already approved concept (a request carrying
    # `reuseConceptFromJobId`). Replaces CONCEPT and REVIEW_CONCEPT: nothing is
    # generated and nothing is re-judged, which is the point.
    REUSE_CONCEPT = "REUSE_CONCEPT"
    # Artifact namespaces rather than workflow stages: immutable design snapshots
    # and the record of each repair. They appear in artifact keys only.
    DESIGN_STATE = "DESIGN_STATE"
    REPAIR = "REPAIR"

    #: Pipeline order. ACCEPT_REQUEST is excluded: it happens in the API Lambda
    #: before the workflow exists.
    PIPELINE = (
        PREFLIGHT,
        PREPARE_COPY,
        ANALYZE_REFERENCE,
        PLAN_LAYOUT,
        GENERATE_PHOTO,
        REUSE_CONCEPT,
        CONCEPT,
        REVIEW_CONCEPT,
        EXTRACT_SCENE,
        DECORATION_OVERLAY,
        CLEAN_PHOTO,
        INDEPENDENT_ASSETS,
        VALIDATE_ASSETS,
        ASSEMBLE,
        RENDER,
        REVIEW,
        FINALIZE,
    )

    # Image-to-text-HTML workflow (handler_text_html.py, a separate deployment).
    # Its own stages, so its artifact keys and progress never look like a
    # layered-design job's. Not part of PIPELINE: the layered workflow never runs them.
    TEXT_INGEST = "TEXT_INGEST"
    TEXT_TRANSCRIBE = "TEXT_TRANSCRIBE"
    TEXT_CLEAN = "TEXT_CLEAN"
    TEXT_BUILD = "TEXT_BUILD"
    TEXT_RENDER = "TEXT_RENDER"
    TEXT_REVIEW = "TEXT_REVIEW"
    TEXT_FINALIZE = "TEXT_FINALIZE"
    TEXT_HTML_PIPELINE = (
        TEXT_INGEST, TEXT_TRANSCRIBE, TEXT_CLEAN, TEXT_BUILD, TEXT_RENDER,
        TEXT_REVIEW, TEXT_FINALIZE,
    )

    ALL = (ACCEPT_REQUEST,) + PIPELINE + (DESIGN_STATE, REPAIR) + TEXT_HTML_PIPELINE

    #: Workflow operations that run inside a stage rather than being one. They
    #: are what a caller needs to know to tell a text repair's failure from the
    #: review that routed it, so a failure records both.
    OPERATIONS = (
        "REPAIR_LIGHT",
        "REPAIR_ASSET",
        "REPAIR_PHOTO",
        "REPAIR_OVERLAY",
        "REBUILD_PHOTO",
        "EXPORT_DESIGN",
    )


class Status:
    """Job statuses. SPEC section 2.4 allowed exactly four; a fifth was added so a
    usable-but-unresolved design is not reported as either a clean success or a
    failure.

    SUCCEEDED                 usable output, and every quality requirement passed
    SUCCEEDED_WITH_WARNINGS   usable output exists, but a quality requirement is
                              unresolved or processing ended early; the result says
                              which, and `publishReady` is false
    FAILED                    no usable candidate could be returned
    """

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    SUCCEEDED_WITH_WARNINGS = "SUCCEEDED_WITH_WARNINGS"
    FAILED = "FAILED"

    ALL = (QUEUED, RUNNING, SUCCEEDED, SUCCEEDED_WITH_WARNINGS, FAILED)
    #: Statuses that carry a stored result a caller can open and edit.
    DELIVERED = (SUCCEEDED, SUCCEEDED_WITH_WARNINGS)
    TERMINAL = (SUCCEEDED, SUCCEEDED_WITH_WARNINGS, FAILED)


class Code:
    """Error codes. Keep these stable; callers branch on them."""

    # Request acceptance
    INVALID_REQUEST = "INVALID_REQUEST"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    UNAUTHORIZED = "UNAUTHORIZED"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"

    # Configuration and capability
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    CONFIGURATION_INVALID = "CONFIGURATION_INVALID"
    CAPABILITY_MISSING = "CAPABILITY_MISSING"
    TRANSPARENCY_UNSUPPORTED = "TRANSPARENCY_UNSUPPORTED"

    # Providers
    PROVIDER_ERROR = "PROVIDER_ERROR"
    PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
    PROVIDER_OUTCOME_UNKNOWN = "PROVIDER_OUTCOME_UNKNOWN"
    PROVIDER_RATE_LIMITED = "PROVIDER_RATE_LIMITED"
    INVALID_MODEL_JSON = "INVALID_MODEL_JSON"

    # Content and assets
    IMPOSSIBLE_CONTENT_REQUIREMENT = "IMPOSSIBLE_CONTENT_REQUIREMENT"
    COPY_INVALID = "COPY_INVALID"
    INVALID_SCENE = "INVALID_SCENE"
    INVALID_TRANSPARENCY = "INVALID_TRANSPARENCY"
    ASSET_INVALID = "ASSET_INVALID"
    ARTIFACT_NOT_FOUND = "ARTIFACT_NOT_FOUND"
    ARTIFACT_ACCESS_DENIED = "ARTIFACT_ACCESS_DENIED"
    REFERENCE_FETCH_FAILED = "REFERENCE_FETCH_FAILED"
    REFERENCE_ADHERENCE_FAILED = "REFERENCE_ADHERENCE_FAILED"
    REFERENCE_CONSTRAINT_CONFLICT = "REFERENCE_CONSTRAINT_CONFLICT"
    REQUIRED_COPY_MISSING = "REQUIRED_COPY_MISSING"
    POLICY_VERSION_MISMATCH = "POLICY_VERSION_MISMATCH"

    # Assembly and delivery
    ASSEMBLY_FAILED = "ASSEMBLY_FAILED"
    RENDER_FAILED = "RENDER_FAILED"
    FONT_MISSING = "FONT_MISSING"
    REVIEW_BLOCKED = "REVIEW_BLOCKED"
    CORRECTION_EXHAUSTED = "CORRECTION_EXHAUSTED"
    MEDIA_DELIVERY_UNAVAILABLE = "MEDIA_DELIVERY_UNAVAILABLE"
    FINAL_HASH_MISMATCH = "FINAL_HASH_MISMATCH"

    # Repair routing and design editing
    REPAIR_ROUTE_UNRESOLVED = "REPAIR_ROUTE_UNRESOLVED"
    REPAIR_NO_PROGRESS = "REPAIR_NO_PROGRESS"
    MANDATORY_CONTENT_MISSING = "MANDATORY_CONTENT_MISSING"
    STALE_DESIGN_VERSION = "STALE_DESIGN_VERSION"
    DESIGN_NOT_EDITABLE = "DESIGN_NOT_EDITABLE"
    INVALID_EDIT = "INVALID_EDIT"

    # Image-to-text-HTML
    #: The image editor returned a frame that does not line up with the source.
    EDIT_MISALIGNED = "EDIT_MISALIGNED"
    #: The source contains something the editor's HTML contract cannot represent.
    CONTRACT_CONFLICT = "CONTRACT_CONFLICT"

    INTERNAL = "INTERNAL"


class LayeredDesignError(Exception):
    """Base for every failure the service reports to a caller.

    `message` is caller-visible. Keep it free of secrets, signed URLs and raw
    provider payloads; put diagnostic detail in logs instead.
    """

    stage: str = Stage.ACCEPT_REQUEST
    code: str = Code.INTERNAL
    retryable: bool = False
    #: What kind of failure this is, for callers that route on it:
    #: "content" (approved copy), "reference-adherence" (structure),
    #: "asset-validation" (layers, transparency, assets), or "technical".
    #: An additive field beside `code`; no existing code changed meaning.
    category: str = "technical"

    def __init__(self, message, stage=None, code=None, retryable=None):
        super().__init__(message)
        self.message = message
        if stage is not None:
            self.stage = stage
        if code is not None:
            self.code = code
        if retryable is not None:
            self.retryable = retryable

    def to_dict(self):
        out = {
            "stage": self.stage,
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "category": self.category,
        }
        # Additive: only present for failures that carry diagnostics, such as the
        # candidate a failed repair loop preserved.
        details = getattr(self, "details", None)
        if details:
            out["details"] = details
        return out


class InvalidRequest(LayeredDesignError):
    stage = Stage.ACCEPT_REQUEST
    code = Code.INVALID_REQUEST


class IdempotencyConflict(LayeredDesignError):
    stage = Stage.ACCEPT_REQUEST
    code = Code.IDEMPOTENCY_CONFLICT


class Unauthorized(LayeredDesignError):
    stage = Stage.ACCEPT_REQUEST
    code = Code.UNAUTHORIZED


class JobNotFound(LayeredDesignError):
    stage = Stage.ACCEPT_REQUEST
    code = Code.JOB_NOT_FOUND


class NotImplementedStage(LayeredDesignError):
    """Raised by a stage that has no implementation yet.

    Invariant 1: a stub never reports success. This exists so an unfinished
    pipeline fails loudly at the real stage name rather than returning a
    plausible-looking empty result.
    """

    code = Code.NOT_IMPLEMENTED

    def __init__(self, stage):
        super().__init__(
            f"Stage {stage} is not implemented yet.", stage=stage, retryable=False
        )


class ConfigurationInvalid(LayeredDesignError):
    stage = Stage.PREFLIGHT
    code = Code.CONFIGURATION_INVALID


class CapabilityMissing(LayeredDesignError):
    stage = Stage.PREFLIGHT
    code = Code.CAPABILITY_MISSING


class TransparencyUnsupported(LayeredDesignError):
    """The configured image model will not return an alpha channel.

    Invariant 7: this is terminal. Never fall back to keying out white, and never
    continue with an opaque overlay.
    """

    stage = Stage.DECORATION_OVERLAY
    code = Code.TRANSPARENCY_UNSUPPORTED


class ProviderError(LayeredDesignError):
    code = Code.PROVIDER_ERROR
    retryable = True


class ProviderTimeout(ProviderError):
    code = Code.PROVIDER_TIMEOUT


class ProviderRateLimited(ProviderError):
    code = Code.PROVIDER_RATE_LIMITED


class ProviderOutcomeUnknown(LayeredDesignError):
    """A paid generation may or may not have happened.

    SPEC section 6: fail rather than blindly pay twice. Not retryable, because a
    retry is exactly the thing that would double-charge.
    """

    code = Code.PROVIDER_OUTCOME_UNKNOWN
    retryable = False


class InvalidModelJson(LayeredDesignError):
    code = Code.INVALID_MODEL_JSON
    retryable = True


class AssemblyFailed(LayeredDesignError):
    """A scene value could not be safely emitted into HTML."""

    stage = Stage.ASSEMBLE
    code = Code.ASSEMBLY_FAILED
    retryable = False


class ImpossibleContentRequirement(LayeredDesignError):
    """The design asks for more than the service will produce - typically more
    generated assets than the bound allows. A caller-fixable condition."""

    stage = Stage.INDEPENDENT_ASSETS
    code = Code.IMPOSSIBLE_CONTENT_REQUIREMENT
    retryable = False


class CopyInvalid(LayeredDesignError):
    """The copy manifest broke a grounding rule: invented facts, dropped
    requiredTexts or merged contact details."""

    stage = Stage.PREPARE_COPY
    code = Code.COPY_INVALID
    category = "content"
    retryable = True


class InvalidScene(LayeredDesignError):
    stage = Stage.EXTRACT_SCENE
    code = Code.INVALID_SCENE
    category = "asset-validation"


class InvalidTransparency(LayeredDesignError):
    """The overlay decoded, but its alpha channel is unusable."""

    stage = Stage.VALIDATE_ASSETS
    code = Code.INVALID_TRANSPARENCY
    category = "asset-validation"


class OverlayRepairNeeded(InvalidTransparency):
    """The overlay is unusable but a bounded repair is still available.

    A separate class rather than a flag: Step Functions can only branch on the
    exception class name, so this is what lets the workflow route to a repair
    instead of failing the job. Once the repairs allowed by SPEC section 4 are
    spent, plain InvalidTransparency is raised and the job ends.
    """

    retryable = True


class AssetInvalid(LayeredDesignError):
    stage = Stage.VALIDATE_ASSETS
    code = Code.ASSET_INVALID
    category = "asset-validation"


class ArtifactNotFound(AssetInvalid):
    """The object is genuinely absent: S3 answered NoSuchKey.

    A subclass of AssetInvalid so the places that already treat an unreadable
    artifact as a bad asset keep working, with a code that says which of the two
    reasons it was. Only this class may be read as "it is not there".
    """

    code = Code.ARTIFACT_NOT_FOUND


class ArtifactAccessDenied(LayeredDesignError):
    """S3 refused the read. The object may well exist.

    Deliberately NOT an AssetInvalid: a missing permission is an operational
    fault, and a handler that falls back on an absent optional artifact must not
    swallow it. S3 answers a GetObject for a key the caller cannot list with 403
    rather than 404, so without this distinction a missing grant looks exactly
    like a missing file.
    """

    code = Code.ARTIFACT_ACCESS_DENIED
    category = "technical"


class ReferenceFetchFailed(LayeredDesignError):
    """A supplied image could not be retrieved. Transient, unlike AssetInvalid,
    which means the image itself is unusable."""

    stage = Stage.CONCEPT
    code = Code.REFERENCE_FETCH_FAILED
    retryable = True


class RenderFailed(LayeredDesignError):
    stage = Stage.RENDER
    code = Code.RENDER_FAILED


class FontMissing(LayeredDesignError):
    """SPEC section 5: a missing font is blocking, never a warning."""

    stage = Stage.RENDER
    code = Code.FONT_MISSING


class ReviewBlocked(LayeredDesignError):
    stage = Stage.REVIEW
    code = Code.REVIEW_BLOCKED


class CorrectionExhausted(LayeredDesignError):
    stage = Stage.REVIEW
    code = Code.CORRECTION_EXHAUSTED


class RepairRouteUnresolved(LayeredDesignError):
    """The review's findings could not be routed to a bounded repair.

    Raised instead of regenerating: a classification that is missing, unknown or
    inconsistent never triggers image generation. The best candidate so far is
    preserved and named in the message.
    """

    stage = Stage.REVIEW
    code = Code.REPAIR_ROUTE_UNRESOLVED
    retryable = False


class RepairNoProgress(LayeredDesignError):
    """A repair did not change the outcome, and repeating it would not either."""

    stage = Stage.REVIEW
    code = Code.REPAIR_NO_PROGRESS
    retryable = False


class MandatoryContentMissing(LayeredDesignError):
    """A candidate lacks mandatory approved text, so it can never be delivered."""

    stage = Stage.REVIEW
    code = Code.MANDATORY_CONTENT_MISSING
    category = "content"
    retryable = False


class StaleDesignVersion(LayeredDesignError):
    """An edit was made against a version of the design that is no longer current."""

    stage = Stage.ACCEPT_REQUEST
    code = Code.STALE_DESIGN_VERSION
    retryable = False


class DesignNotEditable(LayeredDesignError):
    stage = Stage.ACCEPT_REQUEST
    code = Code.DESIGN_NOT_EDITABLE
    retryable = False


class InvalidEdit(LayeredDesignError):
    stage = Stage.ACCEPT_REQUEST
    code = Code.INVALID_EDIT
    retryable = False


class ReferenceAdherenceFailed(LayeredDesignError):
    """The concept still violates the reference policy after the bounded
    concept-repair rounds (SPEC section REVIEW_CONCEPT)."""

    stage = Stage.REVIEW_CONCEPT
    code = Code.REFERENCE_ADHERENCE_FAILED
    category = "reference-adherence"
    retryable = False


class RequiredCopyMissing(LayeredDesignError):
    """No concept candidate carries all of the mandatory approved copy.

    A content failure, reported as such: it is not a layout problem and no amount
    of structural similarity makes up for it. The message names the candidates'
    missing items so the caller sees what is absent rather than a generic
    adherence failure.
    """

    stage = Stage.REVIEW_CONCEPT
    code = Code.REQUIRED_COPY_MISSING
    category = "content"
    retryable = False


class PolicyVersionMismatch(LayeredDesignError):
    """A stored policy or analysis was produced under an incompatible version.

    Reference analyses are reused across stages of a job. Reading one written
    under an older policy as if it satisfied the current one would silently apply
    the wrong rules, so it fails here and names both versions.
    """

    stage = Stage.REVIEW_CONCEPT
    code = Code.POLICY_VERSION_MISMATCH
    retryable = False


class ReferenceConstraintConflict(LayeredDesignError):
    """Mandatory content cannot coexist with the strict reference layout.

    Terminal: the service never silently redesigns, drops content or raises
    designFreedom to resolve it (SPEC section 2.7).
    """

    stage = Stage.REVIEW_CONCEPT
    code = Code.REFERENCE_CONSTRAINT_CONFLICT
    category = "reference-adherence"
    retryable = False


class MediaDeliveryUnavailable(LayeredDesignError):
    """Stable media hosting failed.

    SPEC section 4: fail finalization explicitly rather than persisting a customer
    design whose image URLs will expire.
    """

    stage = Stage.FINALIZE
    code = Code.MEDIA_DELIVERY_UNAVAILABLE
    retryable = True


class FinalHashMismatch(LayeredDesignError):
    """The delivered HTML no longer matches what ASSEMBLE produced.

    Never retryable: a mismatch means an artifact changed underneath the job,
    and re-running would deliver the altered bytes rather than detect them.
    """

    stage = Stage.FINALIZE
    code = Code.FINAL_HASH_MISMATCH
    retryable = False


def as_error_dict(exc, default_stage=Stage.ACCEPT_REQUEST):
    """Coerce any exception into the standard error shape.

    Unexpected exceptions become INTERNAL with a generic message: their text may
    contain provider payloads or credentials and must not reach a caller.
    """
    if isinstance(exc, LayeredDesignError):
        return exc.to_dict()
    return {
        "stage": default_stage,
        "code": Code.INTERNAL,
        "message": "Internal error.",
        "retryable": False,
        "category": "technical",
    }
