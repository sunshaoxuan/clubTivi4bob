# Optional worker result observer, offline integration proof

Run from the checkout root using the existing isolated test environment

```sh
/tmp/bobtv-cast-log-tests-venv/bin/python -m pytest \
  tools/diagnostics/epg_worker_observer_test.py -q -s \
  --basetemp=/tmp/bobtv-worker-observer-run
```

The recorded final run used /tmp/bobtv-worker-observer-20261128-v5 and exited 0.
Two tests passed. Both comparison arms call existing epg_auto_search_worker.run
twice against independently seeded in-memory databases and a fake clock.
The first batch processes an authored identity search; its unchanged worker
output explicitly defers the target. The second processes a due reviewed
official directory target and reads two authored schedule responses.

The optional observer takes the actual returned processedChannels, states and
retry dates. It strips names, bodies, source URLs, model settings and credentials.
Frozen identity hashes accompany the corresponding IDs. The two generated
observations are ingested into the existing rotation ledger immediately after
their worker returns, without hand-authored summary outcomes.

The comparison asserts equality of complete returned results, every mock call
and the entire worker SQLite dump with observation enabled/disabled. Each arm
makes one simulated admission reservation, one simulated model call and two
simulated source checker calls. All real socket connections fail on use. The
optional HTML import stub also fails on use. Both worker results have
published=false and newMappings=0. No unit or scheduling files are touched.
A separate bad-checksum test proves the observer leaves its input result intact.

The common authored public snapshot is checksummed locally and contains one
approved channel with current and future programmes. Its approved ID is supplied
by the fixture's existing publication evidence. The adapter checks that approval,
snapshot membership and current/future timing all intersect. SHA-256 integrity
alone does not establish route approval. The observed public count is existing
shared snapshot coverage, never a claim that this worker published it.

Recorded ledger output has two eligible and unique attempted IDs, one explicit
identity_pending_backoff deferral at 1792244400, zero unaccounted IDs and one
simulated verified-public ID. Its finishedAtUtc=1792201201 and elapsedSeconds=1
come from the fake clock. They provide no production timing measurement.

## Possible minimal production attachment, not implemented

The adapter is independent and has no imports in the production worker. Removing
the diagnostic files fully withdraws it. The current production entry, admission
rules and scheduler therefore do not require rollback.

A future optional sidecar would need the original batch ID, frozen inventory and
identity hashes, original worker JSON output, and the existing publisher verifier's
snapshot bytes, expected hash and approved IDs. Capture identity hashes at the
same read transaction used for batch observation. Feed exactly that verified
snapshot to all group counts. A plain JSON log tail without these inputs is
insufficient.

Run the observer after the original worker completes, as a separate opt-in
diagnostic process. Its failure must affect only its own receipt/exit status,
with no worker retry or publication decision altered. This proof does not install
such a process or a systemd hook. An eventual one-shot ExecStartPost attachment
would require a reviewed unit drop-in and daemon-reload, then take effect at the
next normal service activation. The running worker can finish without restart.
An inline code attachment would likewise take effect on the next process.
Rollback would remove the hook/flag and daemon-reload, preserving the original
timer and allowing any current worker to finish.

Added cost is parsing one local verified snapshot and original batch result,
plus a local ledger transaction and compact receipt writes. No additional
upstream calls are needed. Memory scales with snapshot bytes; storage scales
with batches and frozen channel IDs. Production CPU, latency and contention
overhead have not been benchmarked. Fail-open observation isolation and bounded
local input sizes would need implementation checks before enabling a hook.
Full production inventory rotation remains unmeasured.
