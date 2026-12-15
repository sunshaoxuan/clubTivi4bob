import 'dart:io';
import 'dart:async';
import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/data/datasources/remote/xtream_client.dart';
import 'package:clubtivi/data/models/private_media.dart';
import 'package:clubtivi/data/models/show.dart';
import 'package:clubtivi/data/services/xtream_catalog.dart';
import 'package:drift/drift.dart';
import 'package:drift/native.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:dio/dio.dart';

void main() {
  late db.AppDatabase database;
  late XtreamCatalog catalog;
  late Map<String, Object?> responses;
  late List<String> calls;
  int? rejectedStatus;
  Future<void> add(
    String id, {
    String password = 'test pass',
    bool enabled = true,
  }) => database.upsertProvider(
    db.ProvidersCompanion.insert(
      id: id,
      name: id,
      type: 'xtream',
      url: const Value('https://example.test/base'),
      username: const Value('local user'),
      password: Value(password),
      enabled: Value(enabled),
    ),
  );
  setUp(() async {
    database = db.AppDatabase.forTesting(NativeDatabase.memory());
    calls = [];
    rejectedStatus = null;
    responses = {
      'get_vod_categories': [
        {'category_id': 1, 'category_name': 'Drama'},
      ],
      'get_vod_streams': [
        {
          'stream_id': '7',
          'name': 'Arrival (2016)',
          'tmdb_id': '123',
          'category_id': '1',
          'container_extension': 'mkv',
        },
      ],
      'get_series_categories': [],
      'get_series': [
        {'series_id': 7, 'name': '三体', 'releaseDate': '2023-01-01'},
      ],
      'get_series_info': {
        'episodes': {
          '2': [
            {
              'id': '55',
              'episode_num': 3,
              'container_extension': 'ts',
              'title': '第三集',
            },
          ],
          '1': [
            {'id': 23, 'episode_num': '1'},
          ],
        },
      },
    };
    await add('a');
    catalog = XtreamCatalog(database, (p) {
      final dio = Dio()
        ..interceptors.add(
          InterceptorsWrapper(
            onRequest: (options, handler) async {
              final action = options.queryParameters['action'] as String;
              calls.add(action);
              expect(options.queryParameters['username'], p.username);
              expect(options.queryParameters['password'], p.password);
              if (rejectedStatus != null) {
                handler.reject(
                  DioException(
                    requestOptions: options,
                    response: Response(
                      requestOptions: options,
                      statusCode: rejectedStatus,
                    ),
                    type: DioExceptionType.badResponse,
                  ),
                );
                return;
              }
              expect(options.followRedirects, isFalse);
              if (action == 'get_series_info') {
                expect(options.queryParameters['series_id'], 7);
              }
              final data = await Future<Object?>.value(responses[action]);
              if (data == null) {
                handler.reject(DioException(requestOptions: options));
                return;
              }
              handler.resolve(
                Response(requestOptions: options, data: data, statusCode: 200),
              );
            },
          ),
        );
      return XtreamClient(
        baseUrl: p.url!,
        username: p.username!,
        password: p.password!,
        dio: dio,
      );
    });
  });
  tearDown(() async {
    await database.close();
  });

  test(
    'unauthenticated and forbidden catalogs cannot create private or public rows',
    () async {
      for (final status in [401, 403]) {
        rejectedStatus = status;
        expect(await catalog.refresh('a'), isEmpty);
        expect(await catalog.browse(MediaKind.movie), isEmpty);
        expect(await catalog.browse(MediaKind.series), isEmpty);
        expect(await database.pendingSharedEvents(), isEmpty);
        expect(await database.getChannelsForProvider('a'), isEmpty);
      }
      expect(calls, isNot(contains('get_series_info')));
    },
  );

  test(
    'source-scoped browsing and failed second account do not expose or alter first account',
    () async {
      await catalog.refresh('a');
      await add('b', password: 'different fixture password');
      rejectedStatus = 403;
      expect(await catalog.refresh('b'), isEmpty);
      expect(await catalog.browse(MediaKind.movie, providerId: 'b'), isEmpty);
      expect(
        (await catalog.browse(
          MediaKind.movie,
          providerId: 'a',
        )).single.providerId,
        'a',
      );
      expect(await database.pendingSharedEvents(), isEmpty);
      final rows = await database
          .customSelect('SELECT * FROM private_media')
          .get();
      for (final row in rows) {
        expect(
          row.data.toString(),
          isNot(contains('different fixture password')),
        );
        expect(row.data.toString(), isNot(contains('https://')));
      }
    },
  );

  test(
    'unknown source and forged unlisted item cannot resolve or contact provider',
    () async {
      const missing = PrivateMedia(
        providerId: 'missing',
        sourceId: 7,
        kind: MediaKind.movie,
        title: 'Fixture',
        category: '',
        extension: 'mp4',
      );
      await expectLater(catalog.resolve(missing), throwsStateError);
      const unlisted = PrivateMedia(
        providerId: 'a',
        sourceId: 99,
        kind: MediaKind.movie,
        title: 'Fixture',
        category: '',
        extension: 'mp4',
      );
      await expectLater(catalog.resolve(unlisted), throwsStateError);
      expect(calls, isEmpty);
    },
  );

  test(
    'coalesces requests, no episode probes or shared channel records',
    () async {
      final first = catalog.refresh('a');
      expect(catalog.refresh('a'), same(first));
      expect(await first, containsAll(MediaKind.values));
      expect(catalog.refreshing('a'), isFalse);
      expect(calls.length, 4);
      expect(await database.getChannelsForProvider('a'), isEmpty);
      final movie = (await catalog.browse(
        MediaKind.movie,
        query: 'arrival',
      )).single;
      expect(movie.category, 'Drama');
      expect(
        (await catalog.resolve(movie)).toString(),
        'https://example.test/base/movie/local%20user/test%20pass/7.mkv',
      );
      expect(calls.length, 4);
      final rows = await database
          .customSelect('SELECT * FROM private_media')
          .get();
      expect(rows.length, 2);
      for (final row in rows) {
        expect(row.data.toString(), isNot(contains('test pass')));
      }
    },
  );
  test(
    'local matches rank TMDB before normalized names and reject conflicting IDs, types and years',
    () async {
      await catalog.refresh('a');
      await add('b');
      responses['get_vod_streams'] = [
        {'stream_id': 7, 'name': 'Arrival (2016)'},
        {'stream_id': 8, 'name': 'Arrival (2020)'},
        {'stream_id': 9, 'name': 'Arrival', 'tmdb_id': 444},
        {'stream_id': 10, 'name': 'Arrival Day'},
      ];
      await catalog.refresh('b');
      calls.clear();
      final matches = await catalog.matches(
        const Show(
          traktId: 1,
          tmdbId: 123,
          title: 'ARRIVAL',
          year: 2016,
          type: ShowType.movie,
        ),
      );
      expect(matches.map((e) => e.providerId), ['a', 'b']);
      expect(
        await catalog.matches(const Show(traktId: 1, title: 'Arrival')),
        isEmpty,
      );
      expect(
        (await catalog.matches(
          const Show(traktId: 1, title: '三体', year: 2023),
        )).length,
        2,
      );
      expect(calls, isEmpty);
    },
  );
  test(
    'series info is fetched only on demand and the specific episode is resolved',
    () async {
      await catalog.refresh('a');
      final series = (await catalog.browse(MediaKind.series)).single;
      expect((await catalog.episodes(series)).map((e) => e.season), [1, 2]);
      expect(
        (await catalog.resolve(
          series,
          season: 2,
          episode: 3,
        )).pathSegments.last,
        '55.ts',
      );
      await expectLater(
        catalog.resolve(series, season: 1, episode: 3),
        throwsStateError,
      );
      responses['get_series_info'] = null;
      await expectLater(
        catalog.episodes(series),
        throwsA(
          predicate((e) => e is StateError && !e.toString().contains('pass')),
        ),
      );
    },
  );
  test(
    'one failed partition preserves saved rows and does not block the other',
    () async {
      await catalog.refresh('a');
      responses['get_vod_streams'] = null;
      responses['get_series'] = [
        {'name': 'Updated', 'series_id': 99},
      ];
      expect(await catalog.refresh('a'), {MediaKind.series});
      expect((await catalog.browse(MediaKind.movie)).single.sourceId, 7);
      expect((await catalog.browse(MediaKind.series)).single.title, 'Updated');
      responses['get_vod_streams'] = [
        {'name': 'malformed', 'stream_id': 4, 'container_extension': '../ts'},
      ];
      await catalog.refresh('a');
      expect((await catalog.browse(MediaKind.movie)).single.sourceId, 7);
    },
  );
  test(
    'disabled, changed and deleted sources cannot resolve old media',
    () async {
      await catalog.refresh('a');
      final m = (await catalog.browse(MediaKind.movie)).single;
      await add('a', enabled: false);
      expect(await catalog.browse(MediaKind.movie), isEmpty);
      await expectLater(catalog.resolve(m), throwsStateError);
      await add('a', password: 'changed');
      expect(await catalog.browse(MediaKind.movie), isEmpty);
      await catalog.refresh('a');
      await database.deleteProvider('a');
      expect(
        await database.customSelect('SELECT * FROM private_media').get(),
        isEmpty,
      );
    },
  );
  test(
    'changing credentials during a response cannot reinsert stale rows',
    () async {
      final gate = Completer<Object?>();
      responses['get_vod_streams'] = gate.future;
      final run = catalog.refresh('a');
      while (!calls.contains('get_vod_streams')) {
        await Future<void>.delayed(const Duration(milliseconds: 5));
      }
      await add('a', password: 'changed');
      gate.complete([
        {'stream_id': 5, 'name': 'Stale'},
      ]);
      expect(await run, isEmpty);
      expect(await catalog.browse(MediaKind.movie), isEmpty);
    },
  );

  test('old v8 database gains the cache without losing its channels', () async {
    await database.close();
    final dir = await Directory.systemTemp.createTemp('bobtv-v8-fixture');
    final file = File('${dir.path}/test.db');
    final previous = db.AppDatabase.forTesting(NativeDatabase(file));
    await previous.upsertProvider(
      db.ProvidersCompanion.insert(id: 'live', name: 'TV', type: 'm3u'),
    );
    await previous.upsertChannels([
      db.ChannelsCompanion.insert(
        id: 'one',
        name: 'Channel',
        providerId: 'live',
        streamUrl: 'https://example.test/live',
      ),
    ]);
    await previous.customStatement('DROP TRIGGER private_media_remove');
    await previous.customStatement('DROP TRIGGER private_media_rebind');
    await previous.customStatement('DROP TABLE private_media');
    await previous.close();
    final reopened = db.AppDatabase.forTesting(NativeDatabase(file));
    try {
      expect(
        (await reopened.getChannelsForProvider('live')).single.name,
        'Channel',
      );
      expect(
        await reopened.customSelect('SELECT * FROM private_media').get(),
        isEmpty,
      );
    } finally {
      await reopened.close();
      await dir.delete(recursive: true);
    }
  });
  test(
    'multiple batches, text JSON and provider-specific snapshot replacement',
    () async {
      responses['get_vod_streams'] = List.generate(
        1001,
        (i) => {'name': 'Movie $i', 'stream_id': i + 1},
      );
      responses['get_series'] = '[{"series_id":"8","name":"New title"}]';
      await catalog.refresh('a');
      expect((await catalog.browse(MediaKind.movie, offset: 1000)).length, 1);
      expect(
        (await catalog.browse(MediaKind.series)).single.title,
        'New title',
      );
      await add('b');
      responses['get_vod_streams'] = [
        {'name': 'Other', 'stream_id': 1},
      ];
      await catalog.refresh('b');
      responses['get_vod_streams'] = [];
      await catalog.refresh('a');
      expect((await catalog.browse(MediaKind.movie)).single.providerId, 'b');
    },
  );
}
