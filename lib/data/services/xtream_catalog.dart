import 'package:drift/drift.dart';
import '../datasources/local/database.dart' as db;
import '../datasources/remote/xtream_client.dart';
import '../models/private_media.dart';
import '../models/show.dart';

typedef XtreamFactory = XtreamClient Function(db.Provider);
int? _positive(Object? value) {
  final n = int.tryParse('$value');
  return n != null && n > 0 ? n : null;
}

String _extension(Object? value) {
  final text = (value ?? 'mp4').toString().toLowerCase();
  if (!RegExp(r'^[a-z0-9]{1,8}$').hasMatch(text)) {
    throw const FormatException('Invalid media extension');
  }
  return text;
}

bool _same(db.Provider a, db.Provider b) =>
    a.id == b.id &&
    a.url == b.url &&
    a.username == b.username &&
    a.password == b.password &&
    a.createdAt == b.createdAt;

/// Device-local only. No public channel registration, probe or stream preloading.
class XtreamCatalog {
  final db.AppDatabase _db;
  final XtreamFactory _open;
  XtreamCatalog(this._db, this._open);
  final _pending = <String, Future<Set<MediaKind>>>{};
  bool refreshing(String id) => _pending.containsKey(id);

  Future<db.Provider> _provider(String id) async {
    final p = await (_db.select(
      _db.providers,
    )..where((p) => p.id.equals(id))).getSingleOrNull();
    if (p == null || p.type != 'xtream' || !p.enabled) {
      throw StateError('Unavailable private source');
    }
    return p;
  }

  /// Returns only successfully replaced partitions; failures retain previous rows.
  Future<Set<MediaKind>> refresh(String id) => _pending.putIfAbsent(
    id,
    () => _refresh(id).whenComplete(() {
      _pending.remove(id);
    }),
  );

  Future<Set<MediaKind>> _refresh(String id) async {
    final updated = <MediaKind>{};
    final provider = await _provider(id);
    final client = _open(provider);
    try {
      for (final kind in MediaKind.values) {
        if (!_same(provider, await _provider(id))) break;
        final movie = kind == MediaKind.movie;
        try {
          final categories = <String, String>{};
          try {
            final rows = await client.catalogData(
              movie ? 'get_vod_categories' : 'get_series_categories',
            );
            if (rows is List) {
              for (final row in rows.whereType<Map>()) {
                if (row['category_id'] == null) continue;
                categories[row['category_id'].toString()] =
                    (row['category_name'] ?? '').toString();
              }
            }
          } catch (_) {
            /* Some providers omit category endpoints. */
          }
          final data = await client.catalogData(
            movie ? 'get_vod_streams' : 'get_series',
          );
          if (data is! List) continue;
          final items = <PrivateMedia>[];
          for (final row in data.whereType<Map>()) {
            final key = _positive(row[movie ? 'stream_id' : 'series_id']);
            final name = (row['name'] ?? row['title'] ?? '').toString().trim();
            if (key == null || name.isEmpty) continue;
            final year = RegExp(r'\b(?:19|20)\d{2}\b').firstMatch(
              [
                row['year'],
                row['releaseDate'],
                row['release_date'],
                name,
              ].join(' '),
            );
            items.add(
              PrivateMedia(
                providerId: id,
                sourceId: key,
                kind: kind,
                title: name,
                tmdbId: _positive(row['tmdb_id'] ?? row['tmdb']),
                year: _positive(year?.group(0)),
                category:
                    categories[row['category_id']?.toString()] ??
                    (row['category_name'] ?? '').toString(),
                extension: movie ? _extension(row['container_extension']) : '',
              ),
            );
          }
          if (items.length != data.length) continue;
          await _db.transaction(() async {
            if (!_same(provider, await _provider(id))) {
              throw StateError('Source changed');
            }
            await _db.customStatement(
              'DELETE FROM private_media WHERE provider_id=? AND kind=?',
              [id, kind.name],
            );
            for (var i = 0; i < items.length; i += 500) {
              await _db.batch((b) {
                for (final m in items.skip(i).take(500)) {
                  b.customStatement(
                    'INSERT OR REPLACE INTO private_media (provider_id,kind,source_id,title,title_key,category,extension,tmdb_id,year) VALUES (?,?,?,?,?,?,?,?,?)',
                    [
                      id,
                      kind.name,
                      m.sourceId,
                      m.title,
                      normalizeMediaTitle(m.title),
                      m.category,
                      m.extension,
                      m.tmdbId,
                      m.year,
                    ],
                  );
                }
              });
            }
          });
          updated.add(kind);
        } catch (_) {
          /* A failed VOD request must not invalidate series or live TV. */
        }
      }
      return updated;
    } finally {
      client.dispose();
    }
  }

  Future<List<PrivateMedia>> _query(String where, List<Variable> args) async {
    final rows = await _db.customSelect(
      '''SELECT m.* FROM private_media m JOIN providers p ON m.provider_id=p.id
      WHERE p.enabled=1 AND p.type='xtream' AND $where''',
      variables: args,
    ).get();
    return rows
        .map(
          (r) => PrivateMedia(
            providerId: r.read('provider_id'),
            kind: MediaKind.values.byName(r.read('kind')),
            sourceId: r.read('source_id'),
            title: r.read('title'),
            category: r.read('category'),
            extension: r.read('extension'),
            tmdbId: r.readNullable('tmdb_id'),
            year: r.readNullable('year'),
          ),
        )
        .toList();
  }

  Future<List<PrivateMedia>> browse(
    MediaKind kind, {
    String? providerId,
    String query = '',
    int offset = 0,
    int limit = 100,
  }) => _query(
    'm.kind=? AND instr(m.title_key,?)>0 '
    "${providerId == null ? '' : 'AND m.provider_id=? '}"
    'ORDER BY m.title_key,m.provider_id,m.source_id LIMIT ? OFFSET ?',
    [
      Variable(kind.name),
      Variable(normalizeMediaTitle(query)),
      if (providerId != null) Variable(providerId),
      Variable(limit.clamp(1, 500)),
      Variable(offset),
    ],
  );

  Future<List<PrivateMedia>> matches(Show show) async {
    final kind = show.type == ShowType.movie
        ? MediaKind.movie
        : MediaKind.series;
    final result = await _query(
      'm.kind=? AND (m.tmdb_id=? OR m.title_key=?) ORDER BY m.provider_id,m.source_id',
      [
        Variable(kind.name),
        Variable(show.tmdbId ?? 0),
        Variable(normalizeMediaTitle(show.title)),
      ],
    );
    return result
      ..removeWhere((m) => m.matchScore(show) == 0)
      ..sort((a, b) => b.matchScore(show).compareTo(a.matchScore(show)));
  }

  Future<db.Provider> _check(PrivateMedia item) async {
    final p = await _provider(item.providerId);
    final saved = await _query(
      'm.provider_id=? AND m.kind=? AND m.source_id=?',
      [
        Variable(item.providerId),
        Variable(item.kind.name),
        Variable(item.sourceId),
      ],
    );
    if (saved.isEmpty ||
        saved.single.title != item.title ||
        saved.single.extension != item.extension) {
      throw StateError('Stale media');
    }
    return p;
  }

  Future<List<PrivateEpisode>> _episodes(
    XtreamClient client,
    int series,
  ) async {
    final data = await client.catalogData('get_series_info', seriesId: series);
    final groups = data is Map ? data['episodes'] : null;
    if (groups is! Map && groups is! List) {
      throw const FormatException('Missing episodes');
    }
    final map = groups is Map ? groups : (groups as List).asMap();
    final result = <PrivateEpisode>[];
    for (final entry in map.entries) {
      final rows = entry.value is List ? entry.value as List : [entry.value];
      for (final row in rows.whereType<Map>()) {
        final id = _positive(row['id']);
        final season = int.tryParse((row['season'] ?? entry.key).toString());
        final number = _positive(row['episode_num']);
        if (id == null || season == null || season < 0 || number == null) {
          continue;
        }
        result.add(
          PrivateEpisode(
            season,
            number,
            id,
            (row['title'] ?? '').toString(),
            _extension(row['container_extension']),
          ),
        );
      }
    }
    return result..sort(
      (a, b) => a.season == b.season
          ? a.number.compareTo(b.number)
          : a.season.compareTo(b.season),
    );
  }

  Future<List<PrivateEpisode>> episodes(PrivateMedia item) async {
    if (item.kind != MediaKind.series) throw ArgumentError('Expected a series');
    final p = await _check(item);
    final client = _open(p);
    try {
      final list = await _episodes(client, item.sourceId);
      if (!_same(p, await _check(item))) throw StateError('Source changed');
      return list;
    } finally {
      client.dispose();
    }
  }

  /// Return only to the local player. Never persist or log the authenticated URI.
  Future<Uri> resolve(PrivateMedia item, {int? season, int? episode}) async {
    final p = await _check(item);
    final client = _open(p);
    try {
      if (item.kind == MediaKind.movie) {
        if (season != null || episode != null) {
          throw ArgumentError('Movie has no episodes');
        }
        return Uri.parse(
          client.buildVodUrl(
            item.sourceId,
            extension: _extension(item.extension),
          ),
        );
      }
      if (season == null || episode == null) {
        throw ArgumentError('Season and episode required');
      }
      final e = (await _episodes(
        client,
        item.sourceId,
      )).singleWhere((e) => e.season == season && e.number == episode);
      if (!_same(p, await _check(item))) throw StateError('Source changed');
      return XtreamClient.endpoint(
        Uri.parse(client.baseUrl),
        'series/${Uri.encodeComponent(client.username)}/${Uri.encodeComponent(client.password)}/${e.id}.${e.extension}',
      );
    } finally {
      client.dispose();
    }
  }
}
