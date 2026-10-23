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
- No visible layout change is intended. Do not run interactive UI fixtures or
  application startup checks under this task's no-launch constraint.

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
