# Offline EPG rotation ledger

This standard-library entry merges authored worker-shaped receipts. It creates a
local SQLite ledger, freezes the complete inventory document, deduplicates batch
delivery, and reconciles each stable starting channel ID. It does not run search,
read production data, approve channels or verify a remote snapshot. Public
counts depend on the supplied verified-snapshot receipt.

Run from the checkout root

```sh
python3 tools/diagnostics/epg_rotation_ledger.py --demo /tmp/bobtv-rotation-ledger-demo
python3 -m unittest discover -s tools/diagnostics -p epg_rotation_ledger_test.py -v
```

Both commands exit 0. Seven regression cases cover catalogue drift, duplicate
delivery, changed duplicate content, repeated channel attempts across batches,
restart continuation, atomic rollback, incomplete accounting, missing retry and
missing publication evidence. The demo saves inventory.json, two JSONL receipts,
the intermediate open result, final result and state.sqlite3. Its timestamps,
identities and verified snapshot are authored fixtures. Synthetic elapsed time
is 700 seconds. No wall-clock throughput result follows from those timestamps.

Replay the saved batches individually with the same persisted state

```sh
python3 tools/diagnostics/epg_rotation_ledger.py \
  --inventory /tmp/bobtv-rotation-ledger-demo/inventory.json \
  --receipts /tmp/bobtv-rotation-ledger-demo/batch1.jsonl \
  --state /tmp/bobtv-rotation-ledger-restart.sqlite3
python3 tools/diagnostics/epg_rotation_ledger.py \
  --inventory /tmp/bobtv-rotation-ledger-demo/inventory.json \
  --receipts /tmp/bobtv-rotation-ledger-demo/batch2.jsonl \
  --state /tmp/bobtv-rotation-ledger-restart.sqlite3
```

A repeated identical batch is idempotent. A changed receipt with the same batch ID
is rejected. A different frozen catalogue version requires another rotation.
New batches are accepted in time order until all frozen IDs have explicit
reviewed, deferred or verified_public dispositions. An attempted-only record
remains unaccounted. Only then are finishedAtUtc and elapsedSeconds emitted.
Deferrals retain reasons and future retry times. This end marker means inventory
accounting completed with its declared deferrals. It does not establish success
for every channel. A closed ledger accepts identical receipt retries.

The four displayed groups represent mainland official-directory matches,
other mainland channels, non-mainland channels and country-unknown IDs. Grouping
is frozen input evidence, never inferred identity approval. The final sample
has one unique attempted ID in each group; the first group has two attempt
events. Three IDs are deferred and one is in the simulated verified snapshot.
Every group has zero unaccounted IDs after batch two. After batch one the
non-mainland and country-unknown IDs remain unaccounted, so no end is emitted.

## Minimal additive observations for existing batches

Inspection used only local source. Worker result already includes
catalogVersion, checkedAtUtc/finishedAtUtc, processedChannels.channelId,
stage/state and often nextRetryAtUtc. Existing exploration round receipts have
a per-batch database ID and verified publication deltas, but omit the full
processed ID observations and frozen starting inventory.

An additive receipt sidecar can carry the following, without changing admission,
selection, retry, fetching or publication decisions.

* At rotation start, persist rotationId, startedAtUtc, catalogVersion and the
  complete eligible channel ID, identity hash and group set. Persist its hash.
* On each existing batch, link its stable batch ID and rotation ID, keep original
  timestamps, and copy the original processed channel IDs and stages.
* Add rotationObservations containing channelId, identityHash and explicit
  accounting outcome. Deferred entries need a reason and nextRetryAtUtc.
  A global admission pause needs the frozen IDs actually affected and their
  observed retry/lease state. An unvisited ID remains unaccounted.
* Attach the complete verified published channel ID set, snapshot SHA-256 and
  verification result at a specified time. Publication deltas alone cannot
  reconstruct baseline coverage. Preserve observed shared-publication attribution.
* Reconcile the frozen ID set before writing the end marker. Retain new catalogue
  admissions for another inventory, with drift explicitly recorded.

Current material cannot recover missing historical inventory and per-ID state.
Future additive observations can supply them. Implementing such observations
would require a separately scoped backend change and read-only queue capture at
batch boundaries. This local diagnostic makes no backend change. It establishes
no completed live inventory rotation and gives no basis to change its period.
