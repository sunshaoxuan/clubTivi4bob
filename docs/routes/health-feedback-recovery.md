# Playback health and route recovery candidate

This candidate connects the existing player health tracker, persistent client outbox, inventory event API, regional ranking and channel recovery worker. It changes no production jobs or source allowlists.

Actual main and promoted playback paths report attempts. Decoded playback reports success through the existing ready callback. Opening errors report only a fixed category. Network errors, timeouts, restricted responses and unknown failures do not lower shared route scores. HTTP 404/410 and decoder errors provide route-failure evidence. User navigation supplies no failure evidence. Existing probe and stall evidence remains supported. Classification is deliberately conservative and does not claim definitive geolocation diagnosis from HTTP status alone.

Health batches send canonical route SHA256 and fixed event fields, with the existing pseudonymous reporter and optional coarse network proof. They omit stream URLs, error text, programme names and user IP. Unknown server route digests are rejected without adding inventory. Personal subscriptions and credentials are not uploaded by the health-only path. Existing non-health inventory behavior is retained.

User-source mode runs only health delivery and requested regional ranking. It never uploads pending metadata through this path. Health events are sampled by route/type for one minute, coalesced in the durable queue and bounded to 500 pending records. Event IDs preserve server retry deduplication. Existing retry/backoff handles transport errors. The player callback queues work asynchronously, independently of switching.

An accepted route failure records a research signal. The existing budgeted recovery worker seeds one job for a channel with no healthy alternative, retaining leases, cooldown and backoff. Reports never retire a route. Decoded recovery clears the stale signal and contributes positive ranking evidence. Regional scoring, sample limits and decay remain in effect. An existing research job may remain pending after a route recovers, subject to the existing worker's validation and backoff.

The existing recovery profiles and approved source documents remain the discovery boundary. Wrong-name and conflicting-country candidates now fail again at the final admission boundary. Existing identity, media redistribution permission and decoded-playback gates remain mandatory. A repository licence alone cannot admit a media stream. No new source has been enabled in this candidate.

Server support for digest-only events must precede client rollout. Older servers may reject those events. This candidate does not migrate old failure history or claim that previously accumulated manual votes have been removed.

Validation uses synthetic catalogue data, temporary SQLite and in-process HTTP, plus Flutter tracker/outbox/ranking/recovery tests. A mocked decoder validates recovery control flow. It does not establish real HLS decoding or visible player behavior. Native macOS, Windows, Android and ARM64 playback remain unverified. No production coverage or route improvement is claimed. Real source research and publication remain blocked for any channel lacking an existing reviewed profile and usable redistribution grant.
