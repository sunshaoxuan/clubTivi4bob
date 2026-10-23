# Isolated progress-window verification

Source: commit 3fa5050, assets/updater/progress_ui.ps1. Windows PowerShell 5.1
STA, 96 DPI, 500x340 client area, 516x379 complete form. Date: 2026-10-23 JST.
Version and status data are simulated; no player, updater worker or installer
was launched. Test-only observation was inserted into a project-local copy.

results.json contains 18 observations across normal logging, exclusive log lock
and a directory occupying the log path. Each case rendered downloading,
verifying, backingUp, installing, installed and failed, then exited cleanly.
Failure preflight required real log-write exceptions; stderr was empty.
The source hash and control observations are in results.json.

contact-sheet.png contains all 18 images unscaled, in three columns and six rows.
Individual images preserve the original render dimensions. These are live-form
DrawToBitmap renders after settling; independent desktop capture was unavailable.
No screenshot alone proves log failure, timer behavior or installation success.
Combine screenshots with the actual fixture assertions. No full geometry or
release-readiness certification is claimed. Details and limitations are recorded
in ../../progress-log-failure-20261023.md.

The primary agent reviewed the complete sheet and three key original-size images.
Gemini 3.8 Flash High independently reviewed the same three key images after a
successful image-input probe. State text and feedback were present without
observed clipping. Existing disabled-button contrast is low. Failed=100 input
produces a full green bar under the unchanged production renderer.
