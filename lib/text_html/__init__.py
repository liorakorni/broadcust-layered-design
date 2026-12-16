"""Image-to-text-HTML: turn a finished marketing image into the editor's HTML.

One cleaned background image (the marketing lettering removed) plus one
independently editable `.words > .text` block per text block, optionally with
editable text backgrounds. The HTML is produced by the SAME builder and scene
validator as the layered-design pipeline (lib/assemble_html.py, lib/schemas.py);
this package only replaces how the layers are obtained.

Modules:
  request   start-request validation (the public input contract)
  layout    transcription JSON -> validated scene
  clean     text-removal mask, provider framing and composite
  review    visual-review verdict and the repair decision
  select    coherent candidate selection and the result document
  store     job record persistence (reuses lib/jobs.py's table and conventions)
  stages    one function per workflow stage
"""
