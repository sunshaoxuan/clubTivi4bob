# BobTV channel catalog synchronization contract

This document defines the implemented website contract for fast first launch. It
does not replace the existing `/api/v1/sources` endpoint, whose reviewed-source
directory currently has a different schema and may legitimately be empty.

## Publication model

The website prepares the catalog ahead of time. Its database stores a stable
channel identity, display name, preassigned category, country or region, sort
position, EPG mapping, logo and one or more reviewed public routes. Route
provenance, last successful verification time and health score stay associated
with each route. User subscriptions, authentication parameters, local network
addresses, playback history and device identifiers must never be published.

The website publishes a complete, immutable catalog snapshot only after all
records have passed validation. A failed or partial generation keeps the
previous snapshot available. Channel and route IDs must remain stable between
snapshots so favorites, retired routes and local health history survive updates.

## Public API

`GET /api/v1/channel-catalog/manifest` returns a small JSON document. The
server should support `ETag` and conditional requests. An example follows:

```json
{
  "schemaVersion": 1,
  "version": "2026-09-27T12:00:00Z.1",
  "generatedAt": "2026-09-27T12:00:00Z",
  "channelCount": 2000,
  "routeCount": 30000,
  "snapshotUrl": "/api/v1/channel-catalog/snapshots/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.json.gz",
  "compressedBytes": 2500000,
  "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

`GET /api/v1/channel-catalog/snapshots/{sha256}.json.gz` returns an
immutable gzip-compressed UTF-8 JSON document. `sha256` is calculated over the
compressed response bytes. The response should be cacheable for a long time.
The client rejects a mismatched hash, unsupported schema, duplicate IDs,
oversized document or invalid record before touching its existing catalog.

```json
{
  "schemaVersion": 1,
  "version": "2026-09-27T12:00:00Z.1",
  "categories": [
    {"id": "cn-cctv", "parentId": "cn", "name": "央视", "sortOrder": 10},
    {"id": "cn", "parentId": null, "name": "中国", "sortOrder": 10}
  ],
  "channels": [
    {
      "id": "cctv-5-plus",
      "name": "CCTV-5+ 体育赛事",
      "categoryId": "cn-cctv",
      "countryCode": "CN",
      "regionCode": null,
      "sortOrder": 25,
      "epgId": "cctv5plus",
      "logoUrl": null,
      "routes": [
        {
          "id": "example-route",
          "url": "https://media.example.org/live/cctv5plus.m3u8",
          "source": "reviewed-public-source",
          "lastPlayableAt": "2026-09-27T11:50:00Z",
          "healthScore": 0.8
        }
      ]
    }
  ]
}
```

The example values do not represent a real playable route. The server must
distinguish CCTV-5 from CCTV-5+ with separate stable IDs and EPG mappings.
Category IDs form a tree. Countries or regions may be first-level categories;
the client displays the server's order and labels without reclassifying every
route on startup. If a category cannot be resolved, the website explicitly
assigns an `unknown` category for later editorial review.

## Client startup and synchronization

The first frame uses the last valid local catalog, or a small packaged starter
catalog on a new installation. It never waits for network access or a full
route scan. In the background, the client fetches the manifest and downloads a
snapshot only when its version changes. It decompresses and validates away
from the UI thread, then imports records in bounded batches into a staging
area. A single final transaction makes the complete new catalog visible.

The import preserves local favorites, hidden channels, retired routes and
route weights. Website defaults never overwrite these local decisions. A
network failure or invalid snapshot leaves the last valid catalog usable.
A valid empty snapshot removes the final retired channels and unused categories.
Progress reports include downloaded bytes and imported channel
count. Route verification starts after the catalog is visible and favors the
currently viewed category. New channels appear without rebuilding the entire
visible list on every result.

The current application has a bundled GitHub route snapshot and a separate
`/api/v1/sources` reviewed-source client. The new catalog must be kept in its
own provider or tables during migration. Existing local sources continue to
work until the website catalog is populated and verified. The GitHub crawler
remains a source-discovery mechanism; candidates enter the public catalog only
after review.

## Installation inventory and verification

Every Windows and macOS installation uploads public channel metadata to
`POST /api/v1/channel-catalog/inventory` in pages of at most 200 routes.
The JSON body includes `schemaVersion: 1`, a 64-character application-scoped
`fingerprint`, and `routes`. Each route contains `name`, `url`, `group`,
`source`, optional `epgId`, `logoUrl`, `playableAt` (Unix seconds), and `blocked`.
Successful unchanged pages are checkpointed and skipped on later runs.
Failed pages retry automatically. Private and credential-bearing URLs and
obvious platform livestreams are excluded. Automatic contribution is restricted
to bundled public catalogs, reviewed discovery providers, and credential-free
GitHub subscriptions. Personal M3U subscriptions and Xtream accounts stay local,
including their retirement records. Classification uses saved AI results
where available; unresolved channels remain in the explicit unknown category.

`bobtv-catalog.timer` starts the verification worker every five minutes.
Verification follows HLS playlists to actual media bytes, with bounded
concurrency, timeouts, and public-address checks. Recently verified routes are
published atomically. CCTV-5, CCTV-5+ and 4K variants retain separate identities.
Clients check revisions every minute. Initial server verification
records seed local availability, so a fresh installation does not have to
recheck every route before showing its cards.

`GET /api/v1/channel-catalog/blocked` returns `schemaVersion: 1` and `urls`.
Retirement is monotonic: later inventory uploads cannot restore that URL.
Clients apply these tombstones to all providers, including bundled sources.
The old manifest remains available if generation fails. Deploy the timer and
service files under `website/deploy` alongside the updated website runtime.

## Durable cross-device change events

`POST /api/v1/channel-catalog/events` accepts `schemaVersion: 1`, an
application fingerprint, and at most 200 events. Each event has a unique `id`,
public `url`, and `kind`: `upsert`, `classify`, `health`, `delete`, or `retire`.
Classification includes `group` and `baseRevision`; health observations include
bounded positive `success` and negative `failure` counts. Upserts include
`metadata` (name, group, source, optional EPG ID and logo) and `baseRevision`.
The receipt returns an ID, revision and `applied`, `conflict`, `rejected`, or
`retry` status for each event. Retry receipts remain queued; terminal receipts
remove only the exact acknowledged event ID.

SQLite triggers capture public channel additions, metadata changes and last
route deletions in the same transaction as the local operation. Explicit
classification and retirement events and measured health observations share
the persistent queue. Changes are flushed every 15 seconds in bounded pages,
with retries after disconnection or restart. Server imports suppress triggers
to prevent echoes. Existing saved classifications and bounded historical
health observations are migrated once per local database.

The server deduplicates events by reporter and event ID. Classification uses
compare-and-set revisions so an older installation cannot overwrite a newer
edit. Discovery inventory cannot overwrite manual classification. Tombstones
are monotonic and propagate even if the final route is removed. Snapshots can
represent zero channels and prune unused categories. New routes still require
server verification; client playback observations alone cannot publish them.

Metadata, deletions and weights publish in a background task without waiting
for slow network verification. Verification does not hold the publication
lock. Snapshots carry route revisions and shared health scores. Clients keep
unacknowledged manual edits, reconcile confirmed changes, reject older dated
snapshots, preserve personal favorites during route ID migration, and combine
shared ranking with local network observations. Sync progress is shown beside
the channel list rather than over the video.

Run the full HTTP acceptance test using a Python runtime with
`website/requirements.txt` installed:

```sh
BOBTV_SYNC_E2E_PYTHON=/path/to/python flutter test test/shared_catalog_http_e2e_test.dart
```

The test starts an isolated real HTTP API and multiple independent client
databases. It covers initialization, classification propagation, stale
inventory, additive weights, candidate validation, deletion and fresh-client
bootstrap. No test route is written to the production catalog.

## Public upstream imports

The six upstreams in website/public_sources.json are independent of the legacy
direct-stream /api/v1/sources contract. public_source_catalog.py fetches only
registered playlists, validates every redirect and resolved address with the
existing public HTTP transport, and bounds each response to 8 MiB and 40,000
entries. m3u-ipytv 1.0.2 parses entries; upstream parser warnings are disabled
to avoid logging credentials. Custom player headers and DRM options are skipped.

The public_sources_v1 migration adds two tables to the existing inventory
database. It runs transactionally and once, preserves route IDs, manual edits
and tombstones, and is safe to reopen. Older runtimes ignore these tables on
rollback. An explicit immediate transaction includes migration DDL and its
version marker, serializes concurrent initializations, and permits retry after
an interrupted migration. Category segments exceeding the snapshot's 64-character
limit are skipped before storage. Per-source refreshes replace active membership atomically. Failed,
empty, oversized or structurally incomplete imports keep the last good data.
Historical HTTP provenance remains attached to previously verified routes.

Install bobtv-public-sources.service and bobtv-public-sources.timer alongside
the existing catalog worker. The timer wakes hourly; successful sources refresh
after six hours and failures retry after one hour. A run with any failed source
exits nonzero while retaining successful independent imports. The existing
five-minute catalog worker verifies candidates and publishes snapshots.
Full failing verification batches record attempt times without incrementing
failure counts, so later candidates can advance without globally retiring routes.

### Automatic classification and channel matching

channel_matching.py runs in the existing catalog worker before publication.
Its versioned channel_matching_v1 migration adds persistent channel identities
and route assignments, retaining the current published IDs on first startup.
Category changes do not regenerate channel identity. Manual names, categories,
explicit merges, transfers and global tombstones remain authoritative.

Known station names, explicit aliases and compatible EPG evidence attach new
routes across upstream groups to existing channels. Country, province, language,
time-shift and independent 4K/8K variants guard matching. Conflicting or ambiguous
evidence remains pending and is reconsidered on later worker runs. Verified
unresolved routes retain separate identities. Chinese province and international
country labels reuse the client classifier's exported rules; regenerate them
with dart run tool/export_channel_classification.dart after classifier changes.

The inventory transaction commits migrations and assignments together. Existing
production manual-edit columns are preserved. Previously verified routes remain
published through catalog-server failures until an explicit deletion/retirement;
recent verification state and regional reachability remain separate observations.
source-routes exposes channelId and matching.state/reason for audit. A matching
assignment alone does not bypass media validation or publish a candidate.

Permanent retirement and deletion are keyed by canonical route URL and remain
authoritative through source refresh, name/EPG matching and publication. A new
upstream membership, route ID, hostname case, default port or recent successful
probe cannot clear a tombstone. Source JSON and M3U exports exclude these routes.
Independent replacement URLs may join the same channel without reinstating its
old URLs. Client synchronization preserves its local/global blocked registry
even if a newer snapshot supplies a new route ID and recent verification data.

For deployments onto an independently extended runtime, preserve its app routers,
inventory migrations and worker modules. Add the public-source router explicitly
and deploy only the matching/import/publishing modules and rules. Back up SQLite
with its backup API and preserve the current manifest and immutable snapshots.
Run the new worker against that backup first, checking retained channel IDs,
route membership and an unchanged second publication. Rollback restores the prior
worker/publisher/app files and disables the new upstream timer; the older runtime
ignores added tables. Restore the database only during a coordinated write pause
when reverting data is explicitly necessary, to avoid losing later user edits.

### AI processing of unresolved identities

process_pending_channel_ai.py uses the installed server_worker AI transport and
shared budget for pending inventory matches. The channel_ai_v1 migration stores
versioned metadata signatures, request generations, leases and sanitized decision
states in catalog_ai_decisions. A request contains up to eight distinct metadata
groups and five compatible candidates each, excluding stream URLs and secrets.
The database transaction ends before the request and resumes for result checks.

Only confidence >= 0.95 with a recognized country, valid local scope and compatible
language/feed/type can be accepted. Named targets must be supplied candidates and
still active. Null targets may resolve to the current exact canonical identity;
ambiguous targets remain pending. Previously published unresolved identities are
retained when no existing identity matches. Tombstones, manual edits, transfer
flags, changed revisions and superseded/expired requests reject stale answers.

The existing publisher applies accepted hints and preserves media/access gates.
The worker replays committed hints before new requests, making publication
recoverable after interruption. Uncertain identities retry after one day;
transport/budget failures have bounded backoff. New metadata bypasses old retry
times and untouched work precedes retries. No alternate provider is selected.
The timer wakes one minute after a run of up to four batches; the shared budget
can defer processing. pending-channel-ai-status.json records current progress.
Queue enablement does not assert that every input is identifiable.

For this incremental deployment replace only channel_matching.py and add
channel_ai_matching.py, process_pending_channel_ai.py and their service/timer.
Preserve independently extended inventory, publisher, API and server workers.
Before enabling, use a consistent backup for an unchanged dry run and real AI
pilot. Rollback disables the new timer/service and restores the previous matcher;
the prior runtime ignores the additive decision table. Retain live inventory
and subsequent user edits unless a separately coordinated data rollback is needed.

GET /api/v1/channel-catalog/sources exposes registry and refresh state.
GET /api/v1/channel-catalog/source-routes provides bounded keyset pagination.
GET /api/v1/channel-catalog/source-playlists/{source_id}.m3u exports current
safe candidates for the existing client subscription workflow. Blocked/deleted
routes are filtered from JSON and M3U exports. Multicast candidates are retained
only in this discovery directory and never enter the HTTP verifier or snapshots.

Access labels keep geographic restrictions, IPv6 and operator multicast apart.
Unknown viewing countries remain null, including when tvg-country is present.
Server verification is scoped to catalog-server, with no global reachability
claim. Snapshot route.origins carries sourceId and access for each upstream;
the current client ignores extra fields and requires its own UI change to show
these structured labels. Candidate M3U names carry visible restriction suffixes.
Each exported record has a stable bobtv-route-id. The updated client uses it
for route-level identity while retaining tvg-id for EPG, and treats these
registered live subscriptions as live even under a Movies or Series group.
Older client versions need the parser update to preserve multiple routes with
one EPG ID. Names keep commas outside quoted attribute values.

## Acceptance checks

Verify an empty server, offline launch, interrupted download, hash mismatch,
duplicate channel and route IDs, a removed channel with local favorites, a
retired route reappearing in a later snapshot, and a large catalog on a fresh
installation. The first usable category should appear before background route
verification completes. Measure time to first frame and time to first playable
channel separately.
