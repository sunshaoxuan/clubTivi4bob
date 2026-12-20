import 'dart:convert';
import 'dart:io';

import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/data/services/epg_refresh_service.dart';
import 'package:clubtivi/data/services/server_epg_sync_service.dart';
import 'package:clubtivi/features/guide/epg_sync_notice.dart';
import 'package:drift/drift.dart' show Value;
import 'package:drift/native.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('notice covers syncing, failure with retry, and completion', (
    tester,
  ) async {
    final server = ValueNotifier(const ServerEpgSyncStatus());
    final sources = ValueNotifier(const EpgRefreshStatus());
    var retries = 0;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: MediaQuery(
            data: const MediaQueryData(textScaler: TextScaler.linear(1.5)),
            child: Align(
              alignment: Alignment.topLeft,
              child: SizedBox(
                width: 320,
                child: EpgSyncNoticeBar(
                  server: server,
                  sources: sources,
                  onRetry: () => retries++,
                ),
              ),
            ),
          ),
        ),
      ),
    );
    expect(tester.getSize(find.byType(EpgSyncNoticeBar)).height, 0);

    server.value = const ServerEpgSyncStatus(phase: 'syncing');
    await tester.pump();
    expect(find.text('节目表同步中…'), findsOneWidget);
    expect(find.byKey(const ValueKey('epg-sync-retry')), findsNothing);

    server.value = const ServerEpgSyncStatus(phase: 'failed');
    await tester.pump();
    expect(find.textContaining('节目表下载失败'), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('epg-sync-retry')));
    expect(retries, 1);

    server.value = ServerEpgSyncStatus(
      phase: 'failed',
      version: 'cached',
      coverageEnd: DateTime.now().add(const Duration(hours: 5)),
    );
    await tester.pump();
    expect(find.textContaining('暂用已有节目表'), findsOneWidget);

    server.value = const ServerEpgSyncStatus(phase: 'updated');
    sources.value = const EpgRefreshStatus(failed: {'s': '家庭源'});
    await tester.pump();
    expect(find.textContaining('家庭源'), findsOneWidget);
    sources.value = const EpgRefreshStatus(syncing: true);
    await tester.pump();
    expect(find.text('节目表同步中…'), findsOneWidget);
    sources.value = const EpgRefreshStatus();
    await tester.pump();
    expect(tester.getSize(find.byType(EpgSyncNoticeBar)).height, 0);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    server.dispose();
    sources.dispose();
  });

  test('every language translates the notice', () {
    for (final tag in ['en', 'es', 'fr', 'ja', 'ko', 'zh-CN', 'zh-TW']) {
      final messages =
          jsonDecode(File('assets/i18n/$tag.json').readAsStringSync()) as Map;
      for (final key in [
        '节目表同步中…',
        '节目表下载失败，稍后自动重试',
        '节目表更新失败，暂用已有节目表，稍后自动重试',
        '节目表“{0}”下载失败，稍后自动重试',
        '立即重试',
      ]) {
        expect(messages[key], isNotEmpty, reason: '$tag $key');
      }
    }
  });

  test('failed source is reported, retried and cleared when disabled', () async {
    final database = db.AppDatabase.forTesting(NativeDatabase.memory());
    final service = EpgRefreshService(database)
      ..startAutomaticRefresh();
    await database.upsertEpgSource(
      db.EpgSourcesCompanion.insert(id: 's', name: '家庭源', 
        // An unsupported scheme fails locally without using the network.
        url: 'invalid:guide'),
    );
    final syncing = <bool>[];
    service.state.addListener(() => syncing.add(service.state.value.syncing));
    await expectLater(service.refreshSource('s'), throwsA(anything));
    expect(syncing.first, isTrue);
    expect(service.state.value.syncing, isFalse);
    expect(service.state.value.failed, {'s': '家庭源'});

    syncing.clear();
    await service.retryFailed();
    expect(syncing, contains(true));
    expect(service.state.value.failed, isNotEmpty);

    await (database.update(database.epgSources)
          ..where((row) => row.id.equals('s')))
        .write(const db.EpgSourcesCompanion(enabled: Value(false)));
    final deadline = DateTime.now().add(const Duration(seconds: 5));
    while (service.state.value.failed.isNotEmpty &&
        DateTime.now().isBefore(deadline)) {
      await Future<void>.delayed(const Duration(milliseconds: 50));
    }
    expect(service.state.value.failed, isEmpty);
    await service.shutdown();
    await database.close();
  });
}
