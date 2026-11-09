# US EPG and route enrichment, 2026-11-09

Production acceptance: **PASS for this bounded batch**. Twelve existing US channels now publish EPG. AKC TV has one additional official free-player route. No new catalog channel was created. The remaining six short-playback candidates lack an exact official feed association and remain unpublished.

## Evidence

- `deployment.json`: consistent SQLite backups, configuration hashes, real source fetch receipt, 12 ingestion outcomes, route admission and two-node EPG publisher result.
- `public-acceptance.json`: main and cndrp manifests/snapshots, matching SHA-256, current and future coverage for all 12 channels, original Taipei channels preserved, AKC identity/category/old routes preserved.
- `client-parser.json`: the existing Dart client decoder accepted the real published snapshot. Physical client UI playback was outside this batch.
- `epg-migration-validation.json`: isolated production-module test, initial apply and unchanged repeat, one fixture fetch, wrong East/West identity and changed evidence rejected, expired cache rejected, explicit programme stop times required.
- `website-tests.txt`, `website-test-results.json`, `frozen-candidate.json`: 1,411 website tests passed with one existing dependency warning. The frozen first data batch was unchanged while the suite ran.
- `final-candidate.json`: final hashes and limited evidence reuse. The later data sub-batch added six mappings and an explicit feed-variant field to the operator migration. Its isolated checks were repeated. Website runtime code and configuration behavior were unchanged; only the source scope description changed after the full website run.
- `ccnode-media-verification.json`, `cndrp-media-verification.json`: seven routes fetched with IPv4 and decoded locally from actual remote media samples. Segment URLs are reduced to host names; original candidate URLs, media hashes, byte counts, times and frame counts are retained. This proves short playback, not continuous uptime.

## Applied operator migration

The versioned migration is `tools/apply_us_epg_20261109.py`; its explicit review input is `../us-epg-review-v1.json`. It uses the deployed application modules and preserves retries, source hashes, exact identities and locked approvals. It does not publish or rewrite source configuration by itself.

```text
/opt/bobtv/venv/bin/python apply_us_epg_20261109.py --site-dir /opt/bobtv/site --data-dir /var/lib/bobtv/epg --review us-epg-review-v1.json
```

Run as the existing `bobtv` account after backing up the EPG database and validating the source registry. A repeated migration rejects changed evidence or identities and reuses an unexpired payload through the existing cache validator. Ordinary publication uses `epg_publish_worker.run` and verifies both fixed nodes before activation.

## Recovery boundary

Backup: `/opt/bobtv/backups/us-enrichment-20261109T140029Z`. It contains online SQLite backups with successful `quick_check`, original source/profile configuration, original catalog manifest, operator migration, review JSON and receipt. EPG and catalog are separate transaction domains. The backups are internally consistent per database; no cross-domain transaction is claimed.

For a rollback, first reconcile writes made after this receipt. Prefer narrowly revoking this source's 12 mappings and data grant, publishing the remaining valid EPG, and retiring only the newly added AKC route through normal catalog operations. Restoring whole databases requires quiescing their writers and preserving subsequent unrelated changes. Do not copy a database backup over an active SQLite database or reset public data to an old manifest alone.

No source credentials, private subscriptions, playback histories or authorization tokens were read or exported. The earlier API-probe task's policy-rejected key/container cleanup remains a separate recorded limitation.

Current task cleanup: the container-native test directory was removed and the reused validation container stopped. Automatic approval review rejected deletion of `.task-tmp/us-enrichment-20261109` and its generated Python bytecode with `blocked by policy`. Those local temporary files remain untracked; no alternate deletion method was attempted.
