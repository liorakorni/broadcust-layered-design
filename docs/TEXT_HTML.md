# Image-to-text-HTML (`text-only-v1`)

Converts one **finished** marketing image into Broadcust editor HTML:

- **one** background image: the source with the extracted marketing lettering removed;
- one independently editable `.words > .text` layer per text block;
- optionally (`extractTextBackgrounds: true`) simple text backgrounds rebuilt as editable
  shapes behind their text.

Photographs, people, products, logos (with their lettering), icons, textures, gradients
and decorations stay together in the background image. Wording is never changed: text
replacement happens afterwards in the editor.

It is a separate workflow and a separate deployment (`serverless.text-html.yml`, service
`broadcust-image-to-text-html`). The layered-design functions, operations, workflow, table
and bucket are unchanged.

## Authority and reuse

The HTML contract is the layered-design one, unchanged:

| Concern | Authority reused |
|---|---|
| Nesting, classes, ids, styles | `docs/CONTRACTS.md` section 5, `lib/assemble_html.py` (the builder itself) |
| Scene schema and validation | `lib/schemas.py` (`Scene`, `TextLayer`, `ShapeLayer`, `parse_scene`) |
| Text backgrounds | CONTRACTS §5 "code-owned shapes": `.words.d3001+[data-role=decoration][data-shape=panel]` with an empty `.text`, an effect owned by `layout` |
| Roles | `schemas.ALLOWED_ROLES` (source roles mapped, see below) |
| Geometry | CONTRACTS §6: px from top-left, unitless `line-height`, vision calls with `detail="original"` |
| Statuses and result flags | CONTRACTS §7: `SUCCEEDED`, `SUCCEEDED_WITH_WARNINGS`, `needsReview`, `publishReady`, `warnings[]` shape, coherent selected candidate |
| Providers and models | `lib/providers/vision.py` (`SCENE_MODEL`, `REVIEW_MODEL`), `lib/providers/image.py` (`IMAGE_MODEL`, masked edit) |
| Masked compositing | `lib/edit_mask.preserve_outside`, `outside_difference` |
| Rendering and text fitting | `lib/render.py` (`render`, `fit_text_layers`), Heebo via fontconfig |
| Assets | `lib/media.py` (Cloudinary, deterministic public ids, credentials from Secrets Manager) |
| Jobs | `lib/jobs.py` (owner scope, idempotency claims, conditional counters, execution reconciliation), `lib/artifacts.py` (immutable job-scoped keys, retention tags) |

## Operations (direct Lambda invocation, IAM-authorized)

Function `broadcust-image-to-text-html-<stage>-api`. There is no public HTTP route, same
as layered-design: the trusted Broadcust backend invokes it and supplies
`trustedCallerContext` after authenticating the user.

### Start

```json
{
  "operation": "runImageToTextHtml",
  "trustedCallerContext": {
    "ownerScope": "tenant-123",
    "allowedImagePrefixes": ["https://res.cloudinary.com/broadcust/image/upload/tenant-123/"]
  },
  "request": {
    "requestId": "post-8841-v1",
    "imageUrl": "https://res.cloudinary.com/broadcust/image/upload/tenant-123/finished-post.png",
    "instructions": "Separate all marketing text. Preserve exact Hebrew wording and keep phone numbers LTR.",
    "extractTextBackgrounds": false
  }
}
```

| Field | Rule |
|---|---|
| `requestId` | required, `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`; idempotent per owner |
| `imageUrl` (alias `referenceImageUrl`) | required, https, host in `AUTHORIZED_IMAGE_ORIGINS`, path in `TEXT_HTML_SOURCE_PREFIXES` (if set) and in `allowedImagePrefixes` (if the caller sets it), no credentials/port/traversal; fetched without following redirects, at most 20 MB |
| image | PNG, JPEG or WebP; not animated; 128..4096 px per side; at most 16 MP; EXIF orientation applied; the oriented size becomes the canvas (never forced to 1080x1080, never cropped or stretched) |
| `instructions` | optional string, at most 4000 characters; extraction guidance only |
| `extractTextBackgrounds` | optional boolean (strictly), default `false` |
| other fields | rejected |

Response: `{"success": true, "accepted": true, "jobId": "...", "status": "QUEUED", "pipelineVersion": "text-only-v1", "warnings": [...]?}`.
Requests to rewrite, translate or redesign produce an `INSTRUCTION_NOT_SUPPORTED` warning and are not performed.
Rejection: `{"success": false, "accepted": false, "error": {stage, code, message, retryable, category}}`.

### Status

```json
{ "operation": "getImageToTextHtmlStatus", "jobId": "...", "trustedCallerContext": {"ownerScope": "tenant-123"} }
```

- running: `{"success": true, "status": "RUNNING", "stage": "TEXT_CLEAN", "pipelineVersion": "text-only-v1", "updatedAt": "..."}`
- failed: `{"success": true, "status": "FAILED", "error": {...}}`
- done (`SUCCEEDED` or `SUCCEEDED_WITH_WARNINGS`): `result` and `outcome`. Poll with bounded
  backoff (5 s doubling to 30 s); stop on either delivered status or `FAILED`.

### Result

```json
{
  "html": "<div class=\"image container\" ...>...</div>",
  "htmlHash": "sha256",
  "backgroundUrl": "https://res.cloudinary.com/.../image-to-text-html-dev/<jobId>/background-c1.png",
  "previewUrl": "https://res.cloudinary.com/.../preview-r1.png",
  "width": 1080, "height": 1350,
  "textLayers": [{"id": "block-1", "elementId": "text-1001", "role": "title", "semanticRole": "headline",
                  "text": "...", "x": 0, "y": 0, "width": 0, "height": 0, "zIndex": 11,
                  "fontFamily": "Heebo", "sourceFont": "bold Hebrew sans", "fontSize": 72, "fontWeight": 800,
                  "color": "#FFFFFF", "align": "right", "direction": "rtl", "lineHeight": 1.1, "lineCount": 1,
                  "letterSpacing": 0, "strokeColor": null, "strokeWidth": 0, "rotationDeg": 0,
                  "backgroundId": null, "backgroundElementId": null}],
  "textBackgrounds": [{"id": "text-background-2", "elementId": "text-background-2", "forTextId": "block-2",
                       "kind": "panel", "x": 0, "y": 0, "width": 0, "height": 0, "color": "#FFD43B",
                       "radius": 60, "zIndex": 5}],
  "preservedLettering": [{"text": "ACME", "reason": "logo", "box": {}}],
  "warnings": [{"code": "...", "severity": "info|warning|blocking", "affectedElementIds": [], "message": "...", "suggestedAction": "..."}],
  "needsReview": true, "publishReady": false, "qualityPassed": true,
  "stopReason": "APPROVED | CORRECTION_EXHAUSTED | REPAIR_NO_PROGRESS | NEEDS_HUMAN_REVIEW | <error code>",
  "selectedRevision": 1, "designSelection": [], "assets": [], "assetManifestHash": "sha256",
  "artifacts": {"originalKey": "...", "providerOutputKey": "...", "cleanedKey": "...", "maskKey": "...",
                "htmlKey": "...", "renderKey": "...", "reviewKey": "..."},
  "corrections": {"image": 0, "html": 0},
  "diagnostics": null
}
```

Every field comes from the one selected revision. Unavailable optional values are `null`.
`SUCCEEDED` (`publishReady: true`) only when the review found nothing and no warning above
`info` remains; otherwise `SUCCEEDED_WITH_WARNINGS`. Stage artifacts live in the private
bucket (`artifacts.*` are S3 keys, never public). The background and preview are
published to Cloudinary under the same policy as layered-design deliverables.

## Pipeline

`TEXT_INGEST → TEXT_TRANSCRIBE → TEXT_CLEAN → TEXT_BUILD → TEXT_RENDER → TEXT_REVIEW → (TEXT_CLEAN | TEXT_BUILD)* → TEXT_FINALIZE`
(Step Functions, `workflow-text-html.asl.json`; one stage per worker invocation, 30-minute limit).

1. **Ingest:** fetch, decode, orient, bound. Stores `source.bin` and `original.png`.
2. **Transcribe:** one vision call (`SCENE_MODEL`, strict JSON, `detail="original"`) over the
   original. Instructions go in as a quoted JSON string; text in the pixels is content. Each
   block becomes a scene text layer, validated by `schemas.parse_scene`. It stores the
   transcription, the scene and the layout before any image edit.
3. **Clean:** one masked edit (`IMAGE_MODEL`) of the **original**. The mask covers each block
   padded for antialiasing, outline (2× stroke) and shadow, plus extracted panels. The source is
   letterboxed into the provider frame at a single uniform scale and cut back out the same way.
   Alignment is measured on the kept pixels (`ALIGNMENT_TOLERANCE` 14 levels), and a misaligned
   edit is stored but never composited. Only masked pixels are taken from the edit (feathered
   seam), so everything else is the original byte for byte. It stores the provider output,
   normalized output, mask and selected image separately.
4. **Build:** publish the background, run `assemble_html.assemble`, fit oversized text with
   `render.fit_text_layers` (Chromium and real fonts), then a structural HTML check (one
   background, layer count, unique ids, the only `src` is the background, no script, SVG,
   style, handler or `background-image`).
5. **Render:** `render.render` (fonts and images loaded, overflow, bounds and duplicate-id checks).
6. **Review:** one vision call (`REVIEW_MODEL`) with original, background and render, plus the
   measured checks and a per-block pixel-change test. An unchanged region proves residual text;
   a changed one proves nothing.
   - residual text or damaged artwork → at most **one** image correction (masked edit of the
     current background at the reported regions);
   - placement, line-break or overflow problems → at most **two** HTML/CSS rounds (bounded,
     deterministic geometry patches; no image call);
   - content mismatches → no automatic repair (`NEEDS_HUMAN_REVIEW`).

   Budgets are conditional DynamoDB counters per job. Transient provider errors have separate
   Step Functions retries, and `ProviderOutcomeUnknown` on a paid edit is never retried.
7. **Finalize:** rank usable candidates. Background defects rank worse than layout defects,
   reviewed beats unreviewed, and later revisions win ties. It verifies the HTML hash, publishes
   the preview, writes `result.json`, retains its objects and marks the job. A failure after a
   usable candidate exists delivers that candidate with `LATER_STAGE_FAILED`. With no usable
   candidate, the job is `FAILED`.

## Role mapping

`headline→title`, `subheadline→subtitle`, `body/legal/other→informationItem`, `cta→cta`,
`price/offer→offerDetail`, `date→eventDetail`, `contact/phone/website/email/address→userInformation`,
`businessName→businessName`. Several blocks may share a role. Nothing is merged or dropped to
fit a role.

## Known contract limits (reported as warnings, never hidden)

- **Rotation:** text layers have no rotation property, so rotated text is placed unrotated
  (`CONTRACT_CONFLICT`).
- **Drop shadow:** no text-shadow in the contract; the shadow is removed from the image and not
  rebuilt (`TEXT_EFFECT_NOT_REPRESENTED`).
- **Fonts:** text is set in Heebo, the only renderer-installed family. Source typefaces are
  listed (`FONT_SUBSTITUTED`, info).
- **Line breaks:** the contract has no `white-space: pre-line`. Multi-line blocks keep their
  `\n` in `textLayers[].text`, but the HTML wraps by box width, and the review checks the breaks.
- **Text-to-background grouping:** the HTML has no grouping attribute for it. The link is
  `textLayers[].backgroundId` / `backgroundElementId` in the result.
- **Complex backgrounds** (gradients, textures, torn shapes, badges) stay in the image
  (`TEXT_BACKGROUND_NOT_EXTRACTED`).
- **More than 60 blocks:** `CONTRACT_CONFLICT` failure.

## Deploy

```bash
# prerequisites: Docker running, Serverless v4 signed in (serverless login or SERVERLESS_ACCESS_KEY),
# config.dev.json present (same file as layered-design), AWS profile with deploy rights
npx serverless deploy --config serverless.text-html.yml --stage dev
python scripts/smoke_text_html.py --stage dev                       # no paid calls
python scripts/smoke_text_html.py --stage dev --image-url <authorized sample>   # one paid end-to-end job
```
