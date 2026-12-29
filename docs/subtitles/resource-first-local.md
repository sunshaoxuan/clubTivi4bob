# Resource-first local subtitle alignment

The current client requires `resourceTimelineV1` and requests `localAlignmentOnlyV1`.
The existing `clientClockV1` feature selects the discovery API. No audio, words,
timing samples or playback position are sent. A response containing only server
windows cannot start capture or render subtitles. An unavailable file with known
candidates is reported separately from a search with no matches. The server continues
programme/film verification, discovery, download, cache and separately permitted
translation. It exports an immutable original timeline independently of acoustic
`LOCKED` windows. Legacy clients retain their existing protocol.

Discovery admission is source independent. Every production source needs its
current verified EPG context; there is no channel-name or provider exception for
missing context. The same context, runtime availability and local playback clock
choose the same protocol. Missing context waits and retries without starting
recognition or reopening video. Unbound/private sources keep the existing guard.

Protocol-specific route normalization and official metadata parsing stay in
source adapters. They supply facts, never a separate feature switch. Generic
film identity accepts the existing movie, television-film and direct-video film
types with one unique title/year/IMDb match. A series lacking an exact episode
identity remains unresolved, and ambiguous remakes remain unresolved. An EPG
entry can initiate identity lookup; it does not guarantee a usable subtitle or
prove its edition, timing or delivery permission.

A resource descriptor and its exact hash authorize a session-scoped download.
Full files require the current server-guide programme, with its matching channel,
source, event key and time interval. Player-supplied EPG can still seed discovery,
but its movie-title resolution or an unkeyed programme key does not establish
what is airing and cannot authorize full-file delivery. This check never requires
a server acoustic lock.
The endpoint never accepts an arbitrary provider URL. A changed programme,
missing identity or revoked delivery permission invalidates the download. Source
addresses, account data, speech and playback offsets are absent from cached files.

The server defaults to denying full-file delivery. With schema 1 an independently approved
`/etc/bobtv/subtitle-client-delivery.json` policy must authorize the exact IMDb ID,
provider, language and track digest under `session-viewing`, with an expiring
approval reference. Provider metadata cannot grant this permission. Policy files
are not created or installed by this change. Production rollout requires separate
review of the exact runtime files and delivery authorization. An `internal-qa`
policy used in isolated tests is not a production redistribution approval.

The per-file allowlist is a BobTV control. It is not a provider API requirement.
Schema 2 retains the exact `resources` list and adds an explicit `titleGrants`
list only for agreements covering every original edition of one title from a
specific provider in one language. Each such row replaces `trackSha256` with
`editionScope` set to `all-original-editions` and requires
`allowDerivedTranslations` set to false. Verify the scope and expiration against
the underlying agreement before installation. No agreement is bundled. A
provider name alone, a successful download or an internal QA receipt cannot
authorize production. Original files still use per-download integrity checks.
A schema 1 reader rejects schema 2. Retain the prior policy and restore it before
rolling back the reader. Leave an absent policy absent on rollback.

For older clients without the local-only requirement, at session creation only, a provably absent policy inside the trusted configured
directory negotiates the existing bounded-window protocol and reports
`resourceTimelineV1: false` with `not_configured`. This preserves installed-service
compatibility without exporting a full file or inventing an approval. An existing,
invalid, unreadable, expired or explicitly denying policy never triggers a downgrade.
An already-negotiated resource session also never downgrades after policy removal.
The original resource request remains recorded, so this compatibility path cannot
create paid work or keep another viewer's paid translation job alive.

This anonymous resource protocol cannot create paid translation jobs. Viewing
and derived-output delivery rights do not grant spending authority, and a client
claim of playback/alignment or quota is not trusted. Existing independently
permitted translated files remain deliverable. Paid translation stays on the
existing server-verified legacy playback path; a future resource-mode spending
path would require a separately reviewed trusted caller quota or playback proof.
No quota, connection setting or production policy is introduced here.

After a valid file arrives, the client starts its existing decoded-audio tap and
offline recognizer. It retains bounded timestamped speech while files load and
matches unique ordered four-word cue prefixes inside each edition's original
spoken-language track. Two distinct uniquely identified cue onsets must agree before a local clock is
used; a single clear recognition window can supply them. Silence, missing dialogue
or a weak window does not invalidate an established clock. Fresh reliable onsets
can make bounded incremental corrections without interrupting captions. Repeated
recognition of the same cue cannot repeatedly nudge the offset; explicit conflicting
placements still invalidate it. Neither catching up to the live edge nor a server clock is required.
Only timing-compatible verified tracks from the same edition may render.

New-mode sessions make no dialogue-observation requests, before or after lock.
Programme, edition/selection, media epoch/asset and advert boundaries invalidate
local timing. Old-format sessions explicitly retain the legacy path. Local cache
reuse still requires a fresh authorized descriptor; it cannot grant access.

Validation separates synthetic protocol and lifecycle tests from genuine muted
Mac playback. A passing unit test, downloaded English file or local numeric anchor
alone does not establish visible synchronized captions. New production changes,
client merge and release remain gated on review and actual QA evidence.

The edition's reference language names its immutable timeline, not the film's
spoken audio. Local matching indexes independently authorized non-generated
tracks in their actual language. If a detected spoken-language track is absent,
metadata GETs may request that supported language enum; words, PCM and alignment
observations remain local. The hint grants no identity or resource rights, does
not create a discovery job, and cannot authorize a generated acoustic track.

Tracks from separate providers may share an edition only when the original
reference language and complete reference fingerprint match. Every borrowed
track retains its own provider's delivery approval and original timing evidence.
The bounded export keeps the reference, actual non-generated acoustic language
and selected display track. A generated display and original acoustic track may
share a language; duplicate original tracks in that language are rejected.
Generated flags and variant identities participate in immutable export caching.


Full-file transport retains at most two attempts for each immutable version and
at most eight attempts per viewer. Failed global admission does not consume that
viewer's retry. The HTTP service reserves separate full-file slots (at most four
of the existing 32 general slots) through the complete write, and a process-wide
8 MiB burst / 32 MiB-per-minute byte budget also covers rotating session tokens.
Health, metadata and old subtitle/media paths do not spend those budgets. Busy
or exhausted downloads return a fixed 429 with a bounded retry hint; no IP table,
user content, proxy change or new configuration is involved. Existing expiry,
identity and per-track permission checks run before any download can succeed.


A recognized temporary download-admission response (fixed bounded JSON error and
429) permits at most two delayed retries for an unchanged manifest. Each retry
first reads current metadata and checks the same session, generation and selection.
Backoff is bounded to 30 seconds, and expiry, withdrawal, selection/session changes
and disposal cancel it. Authorization denials, unknown responses and invalid
content never enter this path. A working edition and its clock remain installed
while another admitted edition is temporarily busy. No speech or search request
is generated by a resource retry.
