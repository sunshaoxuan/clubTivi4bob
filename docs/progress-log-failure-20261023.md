# Progress window logging failure isolation

## Goal and scope

Keep Windows updater progress initialization and status handling operational when
diagnostic log writes fail. Change the release source and add regression tests.
Do not publish, install, launch BobTV, or modify the installed updater. Preserve
unrelated working-tree changes.

## Method and acceptance

- Catch diagnostic write failures inside the progress script's Log function.
- Preserve successful timestamped UTF-8 append behavior and caller error policy.
- Execute the production Shown and Tick handlers with headless test doubles.
- Exercise successful writes, exclusive file locks, invalid log destinations and
  injected stream exceptions. Assert timer startup and completed/failed states.
- Parse PowerShell sources, run regression tests on Windows PowerShell and pwsh,
  inspect the diff, and commit only this task's files after passing checks.
- Include the headless check in the existing manual progress-validation workflow;
  do not dispatch that workflow in this task.
- No visible layout change is intended. The follow-up request authorizes an
  isolated progress-window fixture only; BobTV and installers remain prohibited.

## Evidence and result

Source: assets/updater/progress_ui.ps1. Log originally called Add-Content with
ErrorActionPreference=Stop; Shown called Log before timer.Start without isolation.
The existing interactive fixture is tools/windows/test_update_progress_ui.ps1.

Initial pwsh run: all six checks passed. Windows PowerShell's ParseFile interpreted
the BOM-free source as the system code page; the test now explicitly reads UTF-8
before parsing. The deployed asset already receives a BOM in
lib/data/services/windows_update_service.dart, so no production encoding change
is required.

Final review:

- PASS: Windows PowerShell 5.1 and PowerShell 7 each passed all six checks.
  Cases cover append success and actual production Shown/Tick handlers under
  normal writes, exclusive locks, directory destinations, stream exceptions and
  nonterminating write errors. Each handler case checks installing, installed
  and failed states. Fixture files were removed in finally blocks.
- PASS: the original HEAD Log and Shown handler, evaluated in memory with the
  same injected IOException, throw before starting the timer (negative control).
- PASS: modified workflow YAML parsed with the repository's existing Prettier
  dependency; no new dependencies were installed. Workflow remains manual and
  was not dispatched. Native PowerShell regression exit codes are checked.
- PASS: production change is confined to diagnostic exception isolation. It
  keeps the caller error policy and existing event order. No layout, worker,
  download, installation, authorization, or launch behavior was changed.
- PASS: source and test syntax parsed through the executed regression runs.
  Scoped git diff whitespace validation passed. Documentation references were
  checked against the files and observed test results.
- NOT RUN: interactive GUI and installed-app checks, per the user's no-launch
  constraint. These headless results make no claim about production rollout.

Publication and installed-app checks are outside scope.

## Isolated GUI follow-up

User request: verify a real progress window under log-write failures. Use only
project-local fixture directories and simulated status data. Copy the production
script with its deployed BOM encoding; add test-only observation of real controls
without changing its handlers. Pass an empty fixture application directory.
Run normal logging, an exclusively locked log and a directory occupying the log
path. Confirm the real Shown event starts status polling, all six update stages
are displayed, terminal controls update, and closing the fixture exits cleanly.
Retain screenshots and a concise JSON evidence report under this document's
evidence directory; delete temporary fixtures. Inspect final screenshots and the
live accessibility state. Ask Gemini for screenshot-only advisory review when
available. No layout changes, publication, installed files or player startup.

Acceptance: each scenario initializes and displays downloading, verifying,
backingUp, installing, installed and failed; no stderr exception; close succeeds.
No UI geometry is being changed or certified. Screenshot review must identify
pre-existing visual limitations separately from the log-isolation behavior.

The initial GUI run reached four normal states, then the fixture's atomic status
replacement hit a transient read lock. Add a bounded 1.5-second retry to the
fixture writer and rerun the full GUI validation. Production code is unchanged.
The complete run passed 18 control-state assertions and three clean exits.
Initial completion screenshots caught native progress-bar interpolation before
it settled; add a 900ms stable-state observation delay and recapture the full
matrix. The computer-use window inventory did not expose the PowerShell-hosted
fixture. Independent desktop accessibility capture remains unavailable; rendered
WinForms images and real control observations are available. GUI evidence pending
final stable screenshots.

Final GUI verification (2026-10-23 23:19 JST):

- PASS, functional: three real Windows PowerShell 5.1 STA WinForms instances,
  normal/locked/directory log destinations, six states each (18 observations).
  The failure preflight actually attempted Add-Content and required an exception.
  Production Shown/Tick handlers were unchanged in the copied fixture. Both log
  failure cases initialized, polled all states, updated terminal actions and
  closed with exit code 0. All stderr streams were empty.
- PASS, artifacts: 18 stable screenshots and JSON snapshots; client area
  500x340, window 516x379, 96 DPI. Source SHA-256:
  202B8F57CB96AB288B89635C61311708594D6425A8611D4A9A2D131AED225D3E.
  All screenshots use simulated data and version label `fixture`.
- Screenshot review: primary agent inspected the full 18-state contact sheet
  and original-size locked-download, locked-installed and directory-failed
  images. State text, progress and feedback are present, with no observed
  overlap or clipping in those images. This is not an all-layout certification.
  No geometry or visual design changes were made.
- Independent advisory: gemini-3.1-pro-high returned upstream_error on a minimal
  image request. gemini-3.8-flash-high passed the image probe and reviewed the
  three final key screenshots. It reported no missing state content or clipping.
  Existing disabled-button text has low contrast. A failed state with a supplied
  percentage of 100 remains green/full; the fixture deliberately supplied 100,
  which does not establish that real failures always use 100. These observations
  are outside the log-isolation fix and were not changed.
- LIMITATION: independent desktop accessibility/screen capture was unavailable
  because the window inventory did not expose this PowerShell-owned fixture.
  Captures are DrawToBitmap of the live WinForms controls after a 900ms settling
  interval, not desktop compositor captures. Automatic 20-second close and the
  player-launch button were not exercised; closure used a fixture-only signal.
- PASS, boundaries: no installer, update worker, publication or BobTV launch
  command was run. AppDir referenced an empty fixture directory. Temporary
  fixture directories and child processes were removed. A later read-only check
  observed an installed BobTV process started at 23:20:01 JST, after this fixture
  run; it was left untouched. Existing unrelated repository changes were kept.

Evidence: [results](evidence/progress-log-failure-20261023/results.json),
[contact sheet](evidence/progress-log-failure-20261023/contact-sheet.png).
Reproduce: `pwsh -NoProfile -File tools/windows/test_update_progress_log_failure_ui.ps1`.
Final syntax, artifact consistency and scoped git whitespace checks passed.

## User-reported recurrence, 23:26 JST

The user reports seeing the same error twice during what appeared to be two
installations. Overall user-visible acceptance is reopened pending correlation
with the complete error details and timing. The recorded fixture assertions
remain valid for their captured inputs; they do not explain this new report.
This task ran simulated windows only, with no installer execution.

Read-only local recheck: installed file version remains 1.1.9+102. The installed
update-directory progress script still has the original unguarded Log function,
SHA-256 6ADBAB3D666A27EB88E938DA785F068A4DE614E9A9BCEB81F6029C5FF4214C65.
Its last-write time is 22:14:16 JST. Latest status remains installed at
22:19:34 JST; the corresponding Setup log reports success at 22:19:33 JST.
No new installation record matching the reported two errors was found in the
checked status and worker-log metadata. The cause of those two dialogs is not
established. Requested one complete error-detail screenshot to identify the
exception and call stack. No application or installed files were changed.
