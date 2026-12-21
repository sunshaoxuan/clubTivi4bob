import 'dart:convert';
import 'dart:io';

import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/data/models/server_epg_snapshot.dart';
import 'package:clubtivi/data/services/bobtv_api_client.dart';
import 'package:clubtivi/data/services/server_epg_programme_loader.dart';
import 'package:clubtivi/features/guide/guide_screen.dart';
import 'package:clubtivi/features/providers/provider_manager.dart';
import 'package:drift/drift.dart' show Value;
import 'package:drift/native.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _Server extends BobTvApiClient {
  final requests = <List<String>>[];

  @override
  Future<List<int>> downloadEpgProgrammes(Iterable<String> channelIds) async {
    requests.add(channelIds.toList());
    final now = DateTime.now();
    final hour =
        DateTime(now.year, now.month, now.day, now.hour).millisecondsSinceEpoch ~/
        1000;
    return gzip.encode(
      utf8.encode(
        jsonEncode({
          'schemaVersion': 1,
          'version': 'epg-${'b' * 64}',
          'programmes': {
            for (final id in channelIds)
              id: [
                for (final offset in [0, 86400])
                  {
                    'channelId': id,
                    'sourceId': 'source',
                    'originalChannelId': 'original',
                    'title': 'Synthetic $offset',
                    'startUtc': hour + offset,
                    'stopUtc': hour + offset + 3000,
                    'provenance': <String, Object>{},
                  },
              ],
          },
        }),
      ),
    );
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  testWidgets('opening the guide fetches and shows its channel', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final database = db.AppDatabase.forTesting(NativeDatabase.memory());
    await database.upsertProvider(
      db.ProvidersCompanion.insert(id: 'p', name: 'P', type: 'm3u'),
    );
    await database.upsertChannels([
      db.ChannelsCompanion.insert(
        id: 'c',
        providerId: 'p',
        name: 'Synthetic channel',
        streamUrl: 'https://example.org/live.m3u8',
      ),
    ]);
    await database.upsertEpgSource(
      db.EpgSourcesCompanion.insert(
        id: serverEpgSourceId,
        name: 'Managed',
        url: serverEpgManifestUrl,
      ),
    );
    await database.upsertEpgChannels([
      db.EpgChannelsCompanion.insert(
        id: '${serverEpgSourceId}_exact',
        sourceId: serverEpgSourceId,
        channelId: 'exact',
        displayName: 'Synthetic channel',
      ),
    ]);
    await database.upsertMapping(
      db.EpgMappingsCompanion.insert(
        channelId: 'c',
        providerId: 'p',
        epgChannelId: '${serverEpgSourceId}_exact',
        epgSourceId: serverEpgSourceId,
        source: const Value('manual'),
        locked: const Value(true),
      ),
    );
    await database.customStatement(
      'INSERT INTO server_epg_identities VALUES(?,?)',
      [
        'exact',
        jsonEncode({
          'id': 'exact',
          'sourceId': 'source',
          'originalChannelId': 'original',
        }),
      ],
    );
    await database.customStatement(
      "INSERT INTO server_epg_programme_identity_version VALUES(1,'$serverEpgOnDemand')",
    );
    final server = _Server();
    final loader = ServerEpgProgrammeLoader(
      database,
      server,
      decode: decodeServerEpgProgrammes,
    );
    await tester.pumpWidget(
      ProviderScope(
        overrides: [databaseProvider.overrideWithValue(database)],
        child: const MaterialApp(home: GuideScreen()),
      ),
    );
    for (var i = 0; i < 20; i++) {
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 10)),
      );
      await tester.pump(const Duration(milliseconds: 30));
    }
    expect(find.text('Synthetic 0'), findsOneWidget);
    expect(server.requests, [
      ['exact'],
    ]);
    await tester.pumpWidget(const SizedBox());
    loader.dispose();
    await database.close();
  });
}
