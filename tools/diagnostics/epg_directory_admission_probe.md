# Official directory admission probe

The 2026-11-28 local probe calls the existing worker `run` entry against six
fresh in-memory databases, a fixed clock and authored CNTV-shaped JSON.
It seeds a synthetic reviewed identity, structured API phase, allowed official
directory URLs and a cleared lease. The second axis moves next_retry into the
future. Shared and manual pause cases carry admissionRetryAtUtc=1792204800.
Socket connect, settings acquisition, admission reservation and model transport
raise immediately if called. The optional missing Scrapling HTML import is
represented by a fail-on-use stub only in this isolated diagnostic process.
No HTML parser, real network or model output is exercised.

Run from the repository root with the existing local test environment

```sh
/tmp/bobtv-cast-log-tests-venv/bin/python -m pytest \
  tools/diagnostics/epg_directory_admission_probe_test.py -q -s
```

Final command exited 0, with six passing cases. Full console receipt is
`/tmp/bobtv-directory-admission-probe-final.log`.

| Official item | Pause | Simulated response reads | Worker state |
| --- | --- | --- | --- |
| Due, API phase, both URLs allowed | None | 2 | progressed |
| Due, API phase, both URLs allowed | Shared | 0 | waiting_shared_admission |
| Due, API phase, both URLs allowed | Manual | 0 | waiting_manual_action |
| Future retry | None | 0 | idle |
| Future retry | Shared | 0 | waiting_shared_admission |
| Future retry | Manual | 0 | waiting_manual_action |

All cases have zero model requests and zero publication. The ready/unpaused case
reads the mock checker twice. The due/paused case exits before the directory
path. The corresponding early-return block is also present in commit e6e7e6f.
This establishes a reproducible local control-flow condition, with no production
causality conclusion.

## Missing historical signals

The inspected Mac project receipts and excerpts for the 2026-11-28 Scrapling
run contain no complete matching pause state, admissionRetryAtUtc and official
queue readiness record. Older November 15 material records shared admission
pauses under a different policy and cannot establish this later run's cause.
The retained four-channel independent sample has no matching per-batch proof of
reviewed identity, programme phase, next_retry, lease_until and accepted domain
filter for the paused execution instant.

A historical cause needs one batch ID/time paired with its control checkpoint
and the same catalogue version, stable channel ID and identity hash, active flag,
identity phase, retry and lease times, planned URLs and domain-filter result.
Record whether the checker was reached. A channel name or a source response from
another test does not provide this pairing.

## Complete inventory rotation evidence

Begin with an immutable rotation ID, start time and catalogue version. Freeze
the eligible stable channel IDs with identity hashes and three group assignments.
Keep country-unknown IDs explicitly counted. Record each original eligible ID's
attempt time, processing stage, response evidence and outcome. Repeated attempts
increment attempt counts while unique attempted coverage uses a set of IDs.

Record every deferred ID with its specific reason and next eligibility time,
including admission, identity, route, access and programme-data blocks. Preserve
the eligible starting inventory as newer catalogue admissions arrive. At the end,
reconcile all starting IDs to attempted outcomes or explicit deferrals and write
finish time, attempted/deferred/missing ID sets and counts. A run with missing
IDs stays open. Report completed inventory examination with deferrals separately
from verified/public coverage. Public deltas use stable IDs in verified snapshots,
including whether an addition was first publication or restoration.

Existing exploration_rounds record batch timing and observed shared publication
deltas. They lack the frozen inventory, stable cross-batch rotation identity and
end reconciliation needed to prove a complete rotation. This diagnostic provides
no full-inventory elapsed time. Search remains a primary-node responsibility,
with other nodes triggering its authorized interface.
