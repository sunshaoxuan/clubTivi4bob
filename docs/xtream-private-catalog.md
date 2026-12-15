# Private Xtream catalog

This is a client-side feature with no new UI, route, subscription or public API.
After an enabled Xtream source finishes refreshing live channels, ProviderManager
starts a background metadata refresh for that source. It can make four additional
requests (movie categories, movies, series categories, series) to the configured
provider. No video is opened and no episode is requested during a refresh.
There is no polling timer. M3U and resource packages keep their own refresh paths.

## Local integration

- Use ProviderManager.privateCatalog.browse for paged local browsing and matches
  for a Show. A positive TMDB ID match takes precedence. Conflicting IDs are
  excluded. Otherwise the normalized titles must agree, as must known years.
  Movie and series IDs are separate namespaces, also scoped by provider.
- Use episodes for season/episode metadata and resolve for the selected movie
  or episode. Resolution rechecks the provider and retrieves the selected episode
  from the current series response. Supply the returned URI only to local playback.
  It contains account credentials. Never send it to diagnostics, public catalogs,
  remote probes or shared history.
- refresh returns the successfully replaced partitions. Each successful list
  replaces only its own partition in one transaction. An empty list clears it.
  Failed requests and malformed lists preserve the last usable partition.
  Categories are optional. Deleting a provider or changing its endpoint, type or
  credentials clears its private metadata. Disabled sources are excluded.
- The additive SQLite cache is initialized when a v8 database opens. It does not
  add entries to channels, favorites or EPG. No generated Drift schema changes
  or historical migration edits are needed.

## Verification

Run `flutter test test/xtream_private_catalog_test.dart` with the project SDK.
The tests use a Dio interceptor and local SQLite fixtures. Live provider access,
actual decoding and TV casting are outside this test scope.

## Integration review, 2026-12-15

The integrated candidate starts from main 6202b178d7e887ff31e2db17ae57b9fb3f318d5b
and original branch e079a2587a417f54056063a85889009352f408e8. Tests add explicit
401/403 denial, source-scoped isolation, forged/unlisted item rejection and an
empty public synchronization outbox. All provider requests are intercepted using
fictional account fixtures. No real provider, customer catalog or video is used.
The cache remains device-local and follows the existing local-player source
ownership model. This adds no server account endpoint or public catalog export.

Private catalog and EPG tests pass 13 cases. Existing public-sync regression
passes 15 cases with the already-supported public-catalog test define. That define
is used only in the test command. Release builds preserve the default
BOBTV_USER_SOURCES_ONLY policy. Focused static analysis reports no issues.
The existing CI now runs the private-source checks in default mode and shared
privacy regressions in explicit fixture mode without changing triggers or permissions.
