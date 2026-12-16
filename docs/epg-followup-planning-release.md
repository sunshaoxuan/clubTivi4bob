# Paired EPG follow-up release

Runtime scope is exactly website/epg_auto_search.py and website/epg_evidence_review.py.
This integrates f10130e on latest main and preserves the live handoff_sources
non-programme filter, including invalid JSON/XMLTV and HTML rejection.

The fixed pair is checked by packaging, receiver and activator. A missing member,
null baseline, wrong before/after digest or extra archive member fails closed.
The PR artifact job uses no production credentials. Manual main dispatch selects
scope=epg_followup and activate=false for exact two-file staging. Default all
selection is retained, with pair expansion if either paired module is selected.
Neither push nor pull_request can stage or activate production.

Recorded live baseline, 2026-12-16 22:18:35 JST:
- epg_auto_search.py: f704b33ecef7706b7e34c6670b678653fcbf84745c70976c853f94a5ee60fb80, uid/gid 0/0, mode 0664.
- epg_evidence_review.py: 2e9bae4c403e62466f060c24c7a637858d6dda6c3cde795bfcfedc1f132fba79, uid/gid 995/985, mode 0644.

The old bytes are retained in a restricted local rollback record, not copied to
production history. Source hashes must be rechecked immediately before activation;
these timestamps are not a standing release approval.

The installed root-owned activator has SHA256
9ccd018cc75500e4eebb48490fb306d6faf0879499957f2d0ada0b31cc0b3481
and does not admit either module. This repository patch does not update that
installed policy. Production activation remains blocked until the native release
administrator installs the reviewed policy revision and registers the exact
final commit plus both before/after digests through the existing process.
Do not substitute validators, reuse an earlier four-file release approval or
change model/proxy configuration. For an exact pair-only release, activation pauses/resumes only the existing
source-discovery oneshot/timer; it does not restart website/subtitle consumers or
other jobs. Timer settings are not changed.

Rollback validation must preserve both original files and their metadata, verify
consumer health, and restore original running timer state. Existing activator
failure rollback is regression-tested; production rollback has not been exercised.
After actual deployment, inspect natural batches only. Separate identity requests,
programme queries, parsed programme rows and permission-verified publication.
The earlier public coverage increase 41 to 43 was from an existing source refresh,
not this candidate.
