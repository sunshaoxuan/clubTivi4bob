# Recovery-only paired-version validation for PR 48

Forward source is frozen at 80ea5d106be774ff0fd3321bc8f6c59e488888c3.
Recovery payload remains the exact two original modules at
0f2f56f46065446d055b5ec8281585655abde11d. Its existing draft archive is unchanged.
The recovery branch must never merge into main.

Original failure evidence is Actions 49812393698, job 153472590282:
1721 passed / 16 failed. Per-node classification is retained in
`epg-recovery-version-routing-20261216.json` with the original log URL.

All 16 failures are in the added forward follow-up suite: retaining checked
labels (2), differentiating same-name publishers (1), multi-route constraints
(1), new clue dictionary API / unchecked clues (4), new clue binding API (6),
dual-index constraints (1) and long-query constraints (1). The legacy version
lacks that new dictionary and has the captured pre-fix query limitations.
Independent legacy tests verify no unknown label becomes identity evidence and
catalogue country is not promoted. No new old-version compatibility regression
was established by the original failures.

The original new-assertion file is byte-for-byte frozen (SHA256
9e2decd0b7c2bad645a6b0470106d9df026310fbaa9750a63ebf4f2b87626554).
It is not deleted, rewritten, skipped or marked xfail.

The mandatory test command on this exact recovery review branch runs two
independent Python/pytest workspaces:

1. Archive exact forward 80ea5d1 into a temporary checkout and run its FULL
   unchanged 1737-test website suite. Any error/failure/skip fails the gate.
2. Run all recovery-compatible collected cases and added recovery-contract
   tests against the unchanged original hashes. Only the precisely classified
   16 new-feature cases are assigned exclusively to the mandatory forward run.
   Three compatible cases in that same file still run on recovery as well.

Test inventory checks prove no original case disappears; no extra version
routing is allowed. JUnit test counts and absence of skip/failure/error are
checked. Neither subprocess uses continue-on-error or failure suppression.
The recorded result names each tested version and every routed node. This is
explicit version pairing; the forward assertions never run against a falsely
labelled legacy implementation.

The runner verifies old module hashes and exact Git source identity before any
routing. New recovery tests cover exact captured bytes, legacy limits and
safety, real archived old/new four-state combinations, missing members, a half
pair, unknown current bytes, wrong old bytes, absent baselines and wrong source
identity. Router regression tests reject missing tests, expanded routing, bad
JUnit, skips and changed deployment sections.

Only test steps and test-evidence uploads change in existing website/backend CI.
Activation, staging, permissions, environment, SSH settings and runtime files are
unchanged. Non-recovery branches retain their original full-suite command.
No production/administrator action or recovery-artifact publication is included.
The original red CI remains intact as historical evidence.
