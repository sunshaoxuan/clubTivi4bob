import '../../core/user_source_policy.dart';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:crypto/crypto.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../../core/app_diagnostics.dart';
import '../datasources/local/database.dart' as db;
import 'bobtv_api_client.dart';
import 'channel_category_classifier.dart';
import 'channel_category_ai_service.dart';
import 'channel_country_ai_service.dart';
import 'client_fingerprint_service.dart';
import 'public_inventory_policy.dart';
import 'route_identity.dart';
import 'website_channel_catalog_service.dart';
import 'manual_channel_category.dart';

/// Uploads public television metadata in bounded pages. Server verification
/// gates publication; a client success alone never publishes a route.
class ChannelInventorySyncService {
  ChannelInventorySyncService({
    required this.database,
    BobTvApiClient? api,
    this.fingerprintOverride,
    DateTime Function()? now,
  }) : api = api ?? BobTvApiClient(),
       now = now ?? DateTime.now;
  final db.AppDatabase database;
  final BobTvApiClient api;
  final String? fingerprintOverride;
  final DateTime Function() now;
  DateTime? _eventRetryAt;
  int _eventFailures = 0;
  bool _retryLoaded = false;
  final state = ValueNotifier(const WebsiteCatalogProgress());
  Future<void>? _running;
  bool _disposed = false;
  bool _refreshAfterRunning = false;
  Future<int>? _eventsRunning;
  Future<void>? _legacyRunning;
  bool _legacyComplete = false;

  /// Existing installations need one inventory migration. New installations
  /// already receive the website catalog and report subsequent edits via events.
  Future<void> syncLegacyInventoryOnce() {
    if (UserSourcePolicy.enabled || _disposed || _legacyComplete) return Future.value();
    return _legacyRunning ??= _syncLegacyInventoryOnce().whenComplete(
      () => _legacyRunning = null,
    );
  }

  Future<void> _syncLegacyInventoryOnce() async {
    final prefs = await SharedPreferences.getInstance();
    if (_disposed) return;
    const key = 'bobtv_legacy_inventory_migrated_v1';
    if (prefs.getBool(key) == true) {
      _legacyComplete = true;
      return;
    }
    final providers = await database.getAllProviders();
    if (_disposed) return;
    final hasLegacy = providers.any(
      (p) =>
          p.id != WebsiteChannelCatalogService.providerId &&
          isSharedInventoryProvider(
            id: p.id,
            type: p.type,
            url: p.url,
            username: p.username,
            password: p.password,
          ),
    );
    if (hasLegacy) {
      await sync();
      if (_disposed || !state.value.complete || state.value.error) return;
    }
    await prefs.setBool(key, true);
    _legacyComplete = true;
  }

  Future<int> flushEvents() => _eventsRunning ??= _flushEvents().whenComplete(
    () => _eventsRunning = null,
  );

  Future<int> _flushEvents() async {
    if (_disposed) return 0;
    if (!_retryLoaded) {
      _retryLoaded = true;
      _eventRetryAt = DateTime.tryParse(
        (await SharedPreferences.getInstance()).getString(
              'bobtv_event_retry_at_v2',
            ) ??
            '',
      );
    }
    if (_eventRetryAt?.isAfter(now()) ?? false) return 0;
    var acknowledged = 0;
    var mergeConflict = false;
    var waitingForServer = false;
    try {
      await database.migrateLegacySharedEdits();
      if (fingerprintOverride == null) {
        await ClientFingerprintService.instance.initialize();
      }
      final fingerprint =
          fingerprintOverride ??
          ClientFingerprintService.instance.apiFingerprint;
      if (fingerprint == null) return 0;
      final attempted = <String>{};
      for (var page = 0; page < 20 && !_disposed; page++) {
        final pending = await database.pendingSharedEvents(
          healthOnly: UserSourcePolicy.enabled,
          excludedIds: attempted,
        );
        if (pending.isEmpty) break;
        final batch = <Map<String, Object?>>[];
        for (final row in pending) {
          if (UserSourcePolicy.enabled && row['kind'] != 'health') {
            attempted.add(row['id'] as String);
            continue;
          }
          // A merge has a multi-route revision vector. Serialize it after
          // earlier metadata and before another merge, then re-read the queue.
          if (batch.any((e) => ['merge', 'transfer'].contains(e['kind'])) ||
              (['merge', 'transfer'].contains(row['kind']) && batch.isNotEmpty)) {
            break;
          }
          final url = row['url'] as String;
          if (row['kind'] == 'classify' &&
              batch.any((e) => e['url'] == url && e['kind'] == 'upsert')) {
            continue;
          }
          if (!BobTvApiClient.isPublicCatalogUrl(url)) {
            await database.acknowledgeSharedEvent(row['id'] as String);
            continue;
          }
          final payload = Map<String, Object?>.from(row['payload'] as Map);
          if (row['kind'] == 'upsert') {
            final group = payload['group'] as String? ?? '其他';
            if (group != '其他' && !group.startsWith('其他 / ') && !group.startsWith('中国 / ') && !group.startsWith('国际 / ')) {
              final category = ChannelCategoryClassifier.classify(
                name: payload['name'] as String,
                groupTitle: group,
                streamUrl: url,
              );
              payload['group'] = category == '国际'
                  ? '国际 / ${ChannelCategoryClassifier.internationalCountryFor(name: payload['name'] as String, groupTitle: group)}${ChannelCategoryClassifier.isRadioChannel(name: payload['name'] as String, groupTitle: group, streamUrl: url) ? ' / 广播' : ''}'
                  : category == '其他'
                  ? '其他'
                  : '中国 / $category';
            }
          }
          batch.add({
            'id': row['id'],
            if (row['kind'] == 'health')
              'routeDigest': sha256.convert(utf8.encode(canonicalRouteUrl(url))).toString()
            else
              'url': url,
            'kind': row['kind'],
            if (row['kind'] == 'upsert') ...{
              'metadata': payload,
              'baseRevision': await database.sharedRouteRevision(url),
            } else
              ...payload,
          });
        }
        if (batch.isEmpty) continue;
        if (!_disposed && !state.value.waiting) {
          state.value = WebsiteCatalogProgress(
            phase: '正在同步频道变更',
            total: pending.length,
            imported: acknowledged,
          );
        }
        final receipts = await api.uploadChannelEvents(
          fingerprint: fingerprint,
          events: batch,
        );
        attempted.addAll(batch.map((event) => event['id'] as String));
        var completed = 0;
        final receivedIds = <Object?>{};
        for (final receipt in receipts) {
          final matches = batch.where((e) => e['id'] == receipt['id']).toList();
          if (!receivedIds.add(receipt['id']) ||
              matches.length != 1 ||
              ![
                'applied',
                'conflict',
                'rejected',
                'retry',
              ].contains(receipt['status']) ||
              receipt['revision'] is! int ||
              (receipt['revision'] as int) < 0) {
            throw const FormatException('Invalid sync event receipt');
          }
          final event = matches.single;
          if (receipt['status'] == 'retry') continue;
          if (event['kind'] == 'merge') {
            final expected = {
              for (final route in event['routes'] as List)
                route['url'] as String,
            };
            final routes = receipt['routes'];
            if (receipt['status'] == 'applied' ||
                receipt['status'] == 'conflict') {
              if (routes is! List ||
                  routes.length != expected.length ||
                  routes.any(
                    (r) =>
                        r is! Map ||
                        !expected.contains(r['url']) ||
                        r['revision'] is! int ||
                        (r['revision'] as int) < 0,
                  ) ||
                  routes.map((r) => r['url']).toSet().length !=
                      expected.length) {
                throw const FormatException('Invalid merge receipt');
              }
            }
          }
          await database.transaction(() async {
            if (receipt['status'] == 'applied' &&
                (['classify', 'upsert', 'transfer'].contains(event['kind']))) {
              await database.advanceQueuedCategoryRevision(
                event['url'] as String,
                event['baseRevision'] as int,
                receipt['revision'] as int,
              );
              await database.advanceQueuedMergeRevision(
                event['url'] as String,
                event['baseRevision'] as int,
                receipt['revision'] as int,
              );
              await database.advanceQueuedTransferRevision(
                event['url'] as String,
                event['baseRevision'] as int,
                receipt['revision'] as int,
              );
            }
            if (event['kind'] != 'health') {
              await database.setSharedRouteState(
                event['url'] as String,
                receipt['revision'] as int,
              );
            }
            if (event['kind'] == 'merge') {
              for (final route in receipt['routes'] as List? ?? []) {
                await database.setSharedRouteState(
                  route['url'] as String,
                  route['revision'] as int,
                );
                if (receipt['status'] == 'applied') {
                  final original = (event['routes'] as List).firstWhere(
                    (r) => r['url'] == route['url'],
                  );
                  await database.advanceQueuedMergeRevision(
                    route['url'] as String,
                    original['baseRevision'] as int,
                    route['revision'] as int,
                  );
                  await database.advanceQueuedTransferRevision(
                    route['url'] as String,
                    original['baseRevision'] as int,
                    route['revision'] as int,
                  );
                }
              }
              if (receipt['status'] != 'applied') {
                mergeConflict = true;
                for (final route in event['routes'] as List) {
                  await database.customStatement(
                    'DELETE FROM channel_merge_overrides WHERE url=?',
                    [route['url']],
                  );
                }
                final prefs = await SharedPreferences.getInstance();
                await prefs.remove('bobtv_website_catalog_version_v1');
                await database.setSharedCatalogVersion(null);
              }
            }
            if (event['kind'] == 'transfer' && receipt['status'] != 'applied') {
              mergeConflict = true;
              await database.customStatement(
                'DELETE FROM channel_route_transfers WHERE url=?',
                [event['url']],
              );
              await database.customStatement(
                'DELETE FROM channel_merge_overrides WHERE url=?',
                [event['url']],
              );
              final prefs = await SharedPreferences.getInstance();
              await prefs.remove('bobtv_website_catalog_version_v1');
              await database.setSharedCatalogVersion(null);
            }
            await database.acknowledgeSharedEvent(event['id'] as String);
          });
          if (receipt['status'] != 'applied') {
            AppDiagnostics.instance.log('channel_sync_${receipt['status']}', {
              'eventId': event['id'],
              'kind': event['kind'],
            });
          }
          completed++;
        }
        acknowledged += completed;
        final queued = api.lastSyncQueued && receipts.any((r) => r['status'] == 'retry');
        waitingForServer = waitingForServer || queued;
        if (completed == 0 && queued) {
          await _deferEvents(
            api.lastSyncRetryAfter ?? const Duration(seconds: 15),
          );
          break;
        }
        if (completed > 0) _eventFailures = 0;
        await Future<void>.delayed(const Duration(milliseconds: 30));
      }
      final stillPending = (await database.pendingSharedEvents()).isNotEmpty;
      if (!_disposed) {
        state.value = WebsiteCatalogProgress(
          phase: mergeConflict
              ? '频道变更未同步，公共库已变化，请重新选择'
              : stillPending && waitingForServer
              ? '网站已接收变更，等待确认，本机修改已保存'
              : stillPending
              ? '同步待重试，本机修改已保存'
              : '频道变更已同步',
          imported: acknowledged,
          complete: !stillPending,
          error: (stillPending && !waitingForServer) || mergeConflict,
          waiting: stillPending && waitingForServer && !mergeConflict,
        );
      }
    } catch (error, stack) {
      _eventFailures++;
      var delay = Duration(seconds: 15 * (1 << _eventFailures.clamp(0, 8)));
      if (error is BobTvApiException &&
          error.retryAfter != null &&
          error.retryAfter! > delay) {
        delay = error.retryAfter!;
      }
      await _deferEvents(delay);
      if (!_disposed) {
        state.value = const WebsiteCatalogProgress(
          phase: '同步待重试，本机修改已保存',
          error: true,
        );
      }
      AppDiagnostics.instance.recordError('channel_events_sync', error, stack);
    }
    return acknowledged;
  }

  Future<void> _deferEvents(Duration delay) async {
    _eventRetryAt = now().add(
      delay > const Duration(days: 1) ? const Duration(days: 1) : delay,
    );
    await (await SharedPreferences.getInstance()).setString(
      'bobtv_event_retry_at_v2',
      _eventRetryAt!.toUtc().toIso8601String(),
    );
  }

  Future<void> sync({bool refreshAfterRunning = false}) {
    if (UserSourcePolicy.enabled) return Future.value();
    if (_running != null) {
      _refreshAfterRunning |= refreshAfterRunning;
      return _running!;
    }
    return _running = _drainSyncRequests().whenComplete(() => _running = null);
  }

  Future<void> _drainSyncRequests() async {
    do {
      _refreshAfterRunning = false;
      await _sync();
    } while (_refreshAfterRunning && !_disposed);
  }

  Future<void> _sync() async {
    if (_disposed) return;
    try {
      if (fingerprintOverride == null) {
        await ClientFingerprintService.instance.initialize();
      }
      final fingerprint =
          fingerprintOverride ??
          ClientFingerprintService.instance.apiFingerprint;
      if (fingerprint == null) return;
      final categories = await ChannelCategoryAiService().cachedCategories();
      final manualCategories = await ManualChannelCategory.load();
      final countries = await ChannelCountryAiService().cachedCountries();
      final blocked = await database.getSharedBlockedStreamUrls(
        reason: 'user_reported_wrong_content',
      );
      final eligibleProviders = {
        for (final provider in await database.getAllProviders())
          if (isSharedInventoryProvider(
            id: provider.id,
            type: provider.type,
            url: provider.url,
            username: provider.username,
            password: provider.password,
          ))
            provider.id,
      };
      final prefs = await SharedPreferences.getInstance();
      var uploaded = 0;
      var cursor = '';
      final seen = <String>{};
      while (!_disposed) {
        final page = await database.getChannelInventoryPage(cursor);
        if (page.isEmpty) break;
        final checks = await database.getStreamChecksForChannels(page);
        final byUrl = {for (final check in checks) check.streamUrl: check};
        final batch = <Map<String, Object?>>[];
        for (final channel in page) {
          if (channel.streamType != 'live' ||
              !eligibleProviders.contains(channel.providerId) ||
              !seen.add(channel.streamUrl) ||
              !BobTvApiClient.isPublicCatalogUrl(channel.streamUrl) ||
              ChannelCategoryClassifier.isClearlyNonTelevisionRoute(
                name: channel.name,
                groupTitle: channel.groupTitle,
                streamUrl: channel.streamUrl,
              )) {
            continue;
          }
          final key = CategoryNameInput(
            id: channel.id,
            name: channel.name,
            groupTitle: channel.groupTitle,
            tvgId: channel.tvgId,
          ).key;
          final category =
              categories[key] ??
              ChannelCategoryClassifier.classify(
                name: channel.name,
                groupTitle: channel.groupTitle,
                tvgId: channel.tvgId,
                streamUrl: channel.streamUrl,
              );
          var group = category == '国际'
              ? '国际 / ${countries[CountryNameInput(channel.name, channel.groupTitle).key] ?? ChannelCategoryClassifier.internationalCountryFor(name: channel.name, groupTitle: channel.groupTitle, tvgId: channel.tvgId)}${ChannelCategoryClassifier.isRadioChannel(name: channel.name, groupTitle: channel.groupTitle, tvgId: channel.tvgId, streamUrl: channel.streamUrl) ? ' / 广播' : ''}'
              : category == '其他'
              ? '其他'
              : '中国 / $category';
          if (channel.providerId == WebsiteChannelCatalogService.providerId) {
            group = channel.groupTitle ?? group;
          }
          group = manualCategories[channel.streamUrl]?.group ?? group;
          final success = byUrl[channel.streamUrl]?.lastSuccessAt;
          batch.add({
            'name': channel.name,
            'url': channel.streamUrl,
            'group': group,
            'source': channel.providerId,
            'epgId': channel.tvgId,
            'logoUrl':
                channel.tvgLogo != null &&
                    BobTvApiClient.isPublicCatalogUrl(channel.tvgLogo!)
                ? channel.tvgLogo
                : null,
            'playableAt': success == null
                ? null
                : success.millisecondsSinceEpoch ~/ 1000,
            'blocked': blocked.contains(channel.streamUrl),
            if (blocked.contains(channel.streamUrl))
              'reason': 'user_reported_wrong_content',
          });
        }
        if (batch.isNotEmpty) {
          final digest = sha256
              .convert(utf8.encode(jsonEncode(batch)))
              .toString();
          final checkpoint = 'bobtv_inventory_page_v1_${page.first.id}';
          if (prefs.getString(checkpoint) != digest) {
            uploaded += await api.uploadChannelInventory(
              fingerprint: fingerprint,
              routes: batch,
            );
            await prefs.setString(checkpoint, digest);
          }
        }
        cursor = page.last.id;
        if (!_disposed) {
          state.value = WebsiteCatalogProgress(
            phase: '正在上报共享频道',
            imported: uploaded,
          );
        }
        await Future<void>.delayed(const Duration(milliseconds: 30));
      }
      // Retired routes may have been removed from the channel table already.
      final tombstones = blocked
          .where(
            (url) =>
                !seen.contains(url) && BobTvApiClient.isPublicCatalogUrl(url),
          )
          .toList();
      for (var i = 0; i < tombstones.length && !_disposed; i += 200) {
        uploaded += await api.uploadChannelInventory(
          fingerprint: fingerprint,
          routes: tombstones
              .skip(i)
              .take(200)
              .map(
                (url) => <String, Object?>{
                  'name': '已淘汰线路',
                  'url': url,
                  'group': '其他',
                  'source': 'BobTV 用户淘汰',
                  'blocked': true,
                  'reason': 'user_reported_wrong_content',
                },
              )
              .toList(),
        );
      }
      await flushEvents();
      if (!_disposed && !state.value.error) {
        state.value = WebsiteCatalogProgress(
          phase: '频道上报完成，等待网站验证',
          imported: uploaded,
          complete: true,
        );
      }
    } catch (error, stack) {
      if (!_disposed) {
        state.value = const WebsiteCatalogProgress(
          phase: '频道上报暂未完成，将自动重试',
          error: true,
        );
      }
      AppDiagnostics.instance.recordError(
        'channel_inventory_sync',
        error,
        stack,
      );
    }
  }

  Future<void> reportRetirement(String url) async {
    if (UserSourcePolicy.enabled) return;
    if (_disposed || !BobTvApiClient.isPublicCatalogUrl(url)) return;
    try {
      final reported = await database.getSharedBlockedStreamUrls(
        reason: 'user_reported_wrong_content',
      );
      if (!reported.contains(url)) return;
      if (fingerprintOverride == null) {
        await ClientFingerprintService.instance.initialize();
      }
      final fingerprint =
          fingerprintOverride ??
          ClientFingerprintService.instance.apiFingerprint;
      if (fingerprint == null || _disposed) return;
      await api.uploadChannelInventory(
        fingerprint: fingerprint,
        routes: [
          {
            'name': '已淘汰线路',
            'url': url,
            'group': '其他',
            'source': 'BobTV 用户淘汰',
            'blocked': true,
            'reason': 'user_reported_wrong_content',
          },
        ],
      );
      await flushEvents();
    } catch (error, stack) {
      AppDiagnostics.instance.recordError(
        'channel_retirement_upload',
        error,
        stack,
      );
      // The local tombstone remains durable and is retried by the next sync.
    }
  }

  /// Stop scheduling work and join every operation that can still use the DB.
  Future<void> shutdown() async {
    dispose();
    await Future.wait<Object?>([
      ?_running,
      ?_eventsRunning,
      ?_legacyRunning,
    ]);
  }

  void dispose() {
    if (_disposed) return;
    _disposed = true;
    api.close();
    state.dispose();
  }
}
