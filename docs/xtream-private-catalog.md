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
