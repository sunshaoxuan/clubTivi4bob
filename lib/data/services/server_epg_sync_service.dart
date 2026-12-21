import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import '../../core/user_source_policy.dart';
import '../datasources/local/database.dart' as db;
import '../models/server_epg_snapshot.dart';
import '../resource_package/resource_package.dart';
import 'bobtv_api_client.dart';
import 'epg_refresh_service.dart';
import 'server_epg_binding.dart';
import 'server_epg_programme_loader.dart';

class ServerEpgSyncStatus {
  const ServerEpgSyncStatus({
    this.phase = 'idle',
    this.version,
    this.checkedAt,
    this.coverageEnd,
    this.nextCheckAt,
    this.error,
    this.attributions = const [],
  });
  final String phase;
  final String? version;
  final DateTime? checkedAt, coverageEnd, nextCheckAt;
  // Safe diagnostic codes only. Never contains upstream URLs or credentials.
  final String? error;
  final List<ServerEpgAttribution> attributions;

  /// A guide is being fetched or imported right now. Routine version checks of
  /// a current guide stay silent.
  bool get syncing => phase == 'syncing';
  bool expiredAt(DateTime at) =>
      coverageEnd == null || !coverageEnd!.isAfter(at);
}

/// Shared Windows/macOS/Android receiver with exact catalog identity binding.
/// Runtime lifecycle and EPG-only UI invalidation are wired by the app host.
class ServerEpgSyncService {
  ServerEpgSyncService({
    required this.database,
    BobTvApiClient? api,
    DateTime Function()? now,
    this.pollInterval = const Duration(minutes: 5),
    Future<ServerEpgSnapshot> Function(Map<String, Object>)? decode,
    Future<ServerEpgSnapshot> Function(Map<String, Object>)? decodeChannels,
    Future<ServerEpgProgrammes> Function(Map<String, Object>)? decodeProgrammes,
    this.loadRouteCatalog,
    this.requirePlayableChannels = true,
  }) : api = api ?? BobTvApiClient(),
       _ownsApi = api == null,
       _now = now ?? DateTime.now,
       _decode = decode ?? ((message) => compute(decodeServerEpg, message)),
       _decodeChannels =
           decodeChannels ??
           ((message) => compute(decodeServerEpgChannels, message)) {
    loader = ServerEpgProgrammeLoader(
      database,
      this.api,
      now: _now,
      decode: decodeProgrammes,
    );
  }

  final db.AppDatabase database;
  final BobTvApiClient api;
  final bool _ownsApi;
  final DateTime Function() _now;
  final Duration pollInterval;
  final Future<ServerEpgSnapshot> Function(Map<String, Object>) _decode;
  final Future<ServerEpgSnapshot> Function(Map<String, Object>) _decodeChannels;
  late final ServerEpgProgrammeLoader loader;
  final Future<ResourcePackage> Function()? loadRouteCatalog;
  final bool requirePlayableChannels;
  ResourcePackage? _routeCatalog;
  DateTime? _nextRouteCatalogCheck;
  Future<void>? _loadingRouteCatalog;
  final Map<String, DateTime> _requestedGuides = {};
  final state = ValueNotifier(const ServerEpgSyncStatus());
  Timer? _timer;
  Future<bool>? _running;
  DateTime? _retryAt, _nextCheckAt;
  bool _started = false, _disposed = false;
  bool _connectivityRetry = false, _recheckAfterReconnect = false;
  // The server asked clients to wait; a manual retry must respect that too.
  bool _serverBackoff = false;
  StreamSubscription<void>? _channelArrival;
  bool _channelsChanged = false;
  int _failures = 0;
  List<ServerEpgAttribution> _attributions = const [];

  void start() {
    if (_started || _disposed) return;
    _started = true;
    unawaited(check());
  }

  /// Manual retry skips the local backoff but never a server's Retry-After.
  Future<bool> retry() {
    if (_disposed) return Future.value(false);
    if (_running == null && !_serverBackoff) {
      _retryAt = null;
      _failures = 0;
    }
    return check(forceVersionCheck: true);
  }

  /// The catalogue may load after the first check. Sync as soon as it does
  /// instead of leaving the guide empty until the next poll.
  void _waitForChannels() {
    if (!_started || _disposed) return;
    _channelArrival ??= database.watchChannelChanges().listen((_) {
      if (_running != null) {
        _channelsChanged = true;
      } else {
        unawaited(check());
      }
    });
  }

  void _stopWaitingForChannels() {
    unawaited(_channelArrival?.cancel());
    _channelArrival = null;
    _channelsChanged = false;
  }

  void onAppResumed() => unawaited(check(forceVersionCheck: true));
  void onNetworkRestored() {
    if (_disposed) return;
    loader.retryNow();
    if (_running != null) {
      _recheckAfterReconnect = true;
      return;
    }
    _clearConnectivityRetry();
    unawaited(check(forceVersionCheck: true));
  }

  void _clearConnectivityRetry() {
    // A new network can recover a failed local connection immediately. HTTP
    // Retry-After, invalid data and every non-connectivity backoff remain intact.
    if (!_connectivityRetry) return;
    _connectivityRetry = false;
    _retryAt = null;
    _nextCheckAt = null;
    _failures = 0;
  }

  Future<bool> check({bool forceVersionCheck = false}) {
    if (_disposed) return Future.value(false);
    return _running ??= _check(forceVersionCheck).whenComplete(() {
      _running = null;
      final catchUp = _recheckAfterReconnect && _connectivityRetry;
      _recheckAfterReconnect = false;
      if (catchUp && !_disposed) {
        _clearConnectivityRetry();
        unawaited(check(forceVersionCheck: true));
      } else if (_channelsChanged && !_disposed) {
        _channelsChanged = false;
        unawaited(check());
      } else {
        _schedule();
      }
    });
  }

  Future<ServerEpgManifest?> _installed() async {
    final row = await database
        .customSelect('SELECT manifest FROM server_epg_receipt WHERE id=1')
        .getSingleOrNull();
    return row == null
        ? null
        : ServerEpgManifest.parse(jsonDecode(row.read<String>('manifest')));
  }

  /// Channels only. Programmes follow for the ones that are shown, and those
  /// already stored stay valid as long as their channel comes from one source.
  Future<ServerEpgSnapshot?> _installChannels(
    ServerEpgManifest manifest,
    ServerEpgManifest? installed,
  ) async {
    final bytes = await api.downloadEpgChannelList(manifest);
    if (_disposed) return null;
    final snapshot = await _decodeChannels({
      'bytes': bytes,
      'manifest': manifest.json,
    });
    if (_disposed) return null;
    await database.transaction(() async {
      await _reserveSource();
      final moved = <String>[];
      for (final row
          in await database
              .customSelect(
                'SELECT channel_id,metadata FROM server_epg_identities',
              )
              .get()) {
        final id = row.read<String>('channel_id');
        final old = jsonDecode(row.read<String>('metadata')) as Map;
        final now = snapshot.identities[id];
        if (now == null ||
            now['sourceId'] != old['sourceId'] ||
            now['originalChannelId'] != old['originalChannelId']) {
          moved.add(id);
        }
      }
      for (final id in moved) {
        final epgId = '${serverEpgSourceId}_$id';
        await database.customStatement(
          'DELETE FROM epg_programmes WHERE epg_channel_id=?',
          [epgId],
        );
        await database.customStatement(
          'DELETE FROM server_epg_programme_identities WHERE channel_id=?',
          [epgId],
        );
        await database.customStatement(
          'DELETE FROM server_epg_programme_cache WHERE channel_id=?',
          [id],
        );
      }
      if (installed != null) {
        // What an earlier complete guide left here need not be fetched again.
        await database.customStatement(
          '''
          INSERT OR IGNORE INTO server_epg_programme_cache
          SELECT substr(epg_channel_id,length(source_id)+2),?,?,MAX(start),MAX(stop)
          FROM epg_programmes WHERE source_id=? GROUP BY epg_channel_id
        ''',
          [
            installed.version,
            installed.generatedAt.millisecondsSinceEpoch ~/ 1000,
            serverEpgSourceId,
          ],
        );
      }
      await (database.delete(
        database.epgChannels,
      )..where((row) => row.sourceId.equals(serverEpgSourceId))).go();
      await database.upsertEpgChannels([
        for (final channel in snapshot.guide.channels)
          db.EpgChannelsCompanion.insert(
            id: '${serverEpgSourceId}_${channel.id}',
            sourceId: serverEpgSourceId,
            channelId: channel.id,
            displayName: channel.primaryName,
          ),
      ]);
      await _storeIdentities(snapshot);
      await database.customStatement(
        'INSERT OR REPLACE INTO server_epg_programme_identity_version VALUES(1,?)',
        [serverEpgOnDemand],
      );
      await _storeReceipt(manifest);
      await database.updateEpgSourceRefreshTime(serverEpgSourceId);
      await ServerEpgBinding(database).reconcile();
    });
    return snapshot;
  }

  Future<void> _reserveSource() async {
    final existing = (await database.getAllEpgSources())
        .where((source) => source.id == serverEpgSourceId)
        .firstOrNull;
    if (existing != null && existing.url != serverEpgManifestUrl) {
      throw StateError('Reserved EPG source identity collision');
    }
    if (existing == null) {
      await database.upsertEpgSource(
        db.EpgSourcesCompanion.insert(
          id: serverEpgSourceId,
          name: 'BobTV 服务器节目表',
          url: serverEpgManifestUrl,
        ),
      );
    }
  }

  Future<void> _storeReceipt(ServerEpgManifest manifest) =>
      database.customStatement(
        'INSERT OR REPLACE INTO server_epg_receipt VALUES(1,?)',
        [jsonEncode(manifest.json)],
      );

  Future<void> _storeIdentities(ServerEpgSnapshot snapshot) async {
    await database.customStatement('DELETE FROM server_epg_identities');
    await database.customStatement('DELETE FROM server_epg_attributions');
    await database.batch((batch) {
      for (final entry in snapshot.identities.entries) {
        batch.customStatement('INSERT INTO server_epg_identities VALUES(?,?)', [
          entry.key,
          jsonEncode(entry.value),
        ]);
      }
      for (final credit in snapshot.attributions) {
        batch.customStatement(
          'INSERT INTO server_epg_attributions VALUES(?,?)',
          [credit.sourceId, jsonEncode(credit.json)],
        );
      }
    });
  }

  Future<bool> _check(bool forced) async {
    if (requirePlayableChannels &&
        UserSourcePolicy.enabled &&
        !await database.hasPlayableChannels()) {
      _waitForChannels();
      return false;
    }
    _stopWaitingForChannels();
    final now = _now().toUtc();
    if (_retryAt?.isAfter(now) == true ||
        !forced && _nextCheckAt?.isAfter(now) == true) {
      return false;
    }
    ServerEpgManifest? installed;
    try {
      installed = await _installed();
      await loader.evict();
      _attributions = List.unmodifiable(
        (await database
                .customSelect(
                  'SELECT metadata FROM server_epg_attributions ORDER BY source_id',
                )
                .get())
            .map(
              (row) => ServerEpgAttribution.parse(
                jsonDecode(row.read<String>('metadata')),
              ),
            ),
      );
      final source = (await database.getAllEpgSources())
          .where((row) => row.id == serverEpgSourceId)
          .firstOrNull;
      if (source != null && source.url != serverEpgManifestUrl) {
        throw StateError('Reserved EPG source identity collision');
      }
      if (source != null && !source.enabled) {
        await ServerEpgBinding(database).reconcile();
        await ServerEpgBinding(
          database,
        ).reconcileUserRoutes(null, enabled: false);
        _nextCheckAt = _now().toUtc().add(pollInterval);
        if (!_disposed) {
          state.value = _status('disabled', installed);
        }
        return false;
      }
      if (_disposed) return false;
      if (installed == null ||
          state.value.phase == 'failed' ||
          _status('', installed).expiredAt(now)) {
        state.value = _status('syncing', installed);
      }
      final manifest = await api.fetchEpgManifest();
      if (_disposed) return false;
      var changed = false;
      if (manifest != null) {
        if (installed != null &&
            manifest.generatedAt.isBefore(installed.generatedAt)) {
          throw const FormatException('Regressed EPG manifest');
        }
        if (installed?.version == manifest.version &&
            installed?.sha256 != manifest.sha256) {
          throw const FormatException('Mutated immutable EPG version');
        }
        final programmeReceipt = await database
            .customSelect(
              'SELECT version FROM server_epg_programme_identity_version WHERE id=1',
            )
            .getSingleOrNull();
        final onDemand =
            programmeReceipt?.read<String>('version') == serverEpgOnDemand;
        if (manifest.offersChannels) {
          if (!onDemand ||
              installed?.channelListSha256 != manifest.channelListSha256) {
            if (!state.value.syncing) {
              state.value = _status('syncing', installed);
            }
            final snapshot = await _installChannels(manifest, installed);
            if (snapshot == null) return false;
            installed = manifest;
            _attributions = snapshot.attributions;
            changed = true;
            loader.changed();
          } else if (installed?.version != manifest.version) {
            await _storeReceipt(manifest);
            installed = manifest;
            loader.changed();
          }
        } else if (installed?.version != manifest.version ||
            programmeReceipt?.read<String>('version') != manifest.version) {
          if (!state.value.syncing) {
            state.value = _status('syncing', installed);
          }
          final bytes = await api.downloadEpgSnapshot(manifest);
          if (_disposed) return false;
          final snapshot = await _decode({
            'bytes': bytes,
            'manifest': manifest.json,
            'nowUtc': _now().toUtc().millisecondsSinceEpoch ~/ 1000,
          });
          if (_disposed) return false;
          // A slow download must not commit a guide that expired during I/O.
          final commitAt = _now().toUtc();
          final futureIds = <String>{};
          for (final programme in snapshot.guide.programmes) {
            if (programme.start.isAfter(commitAt)) {
              futureIds.add(programme.channelId);
            }
          }
          for (final id in snapshot.identities.keys) {
            if (!futureIds.contains(id)) {
              throw const FormatException('EPG expired before commit');
            }
          }
          await database.transaction(() async {
            await _reserveSource();
            await (database.delete(
              database.epgChannels,
            )..where((row) => row.sourceId.equals(serverEpgSourceId))).go();
            await EpgRefreshService(
              database,
            ).importParsed(serverEpgSourceId, snapshot.guide, at: commitAt);
            await _storeIdentities(snapshot);
            await database.customStatement(
              'DELETE FROM server_epg_programme_cache',
            );
            await database.customStatement(
              'DELETE FROM server_epg_programme_identities',
            );
            await database.batch((batch) {
              for (final programme in snapshot.programmeIdentities) {
                batch.customStatement(
                  'INSERT INTO server_epg_programme_identities VALUES(?,?,?,?)',
                  [
                    '${serverEpgSourceId}_${programme['catalogChannelId']}',
                    programme['startUtc'],
                    programme['stopUtc'],
                    jsonEncode(programme),
                  ],
                );
              }
            });
            await database.customStatement(
              'INSERT OR REPLACE INTO server_epg_programme_identity_version VALUES(1,?)',
              [manifest.version],
            );
            await _storeReceipt(manifest);
            await ServerEpgBinding(database).reconcile();
          });
          installed = manifest;
          _attributions = snapshot.attributions;
          changed = true;
        }
      }
      if (!changed && manifest != null) {
        await ServerEpgBinding(database).reconcile();
      }
      if (installed != null &&
          loadRouteCatalog != null &&
          await database.hasPlayableChannels()) {
        await _bindUserRoutes(now);
      }
      _failures = 0;
      _connectivityRetry = false;
      _serverBackoff = false;
      _retryAt = null;
      _nextCheckAt = _now().toUtc().add(pollInterval);
      if (!_disposed) {
        state.value = _status(
          manifest == null
              ? 'unpublished'
              : changed
              ? 'updated'
              : 'unchanged',
          installed,
        );
      }
      return changed;
    } catch (error) {
      _failures++;
      _connectivityRetry =
          error is SocketException || error is TimeoutException;
      _serverBackoff = error is BobTvApiException && error.retryAfter != null;
      var wait = Duration(
        seconds: math.min(1800, 30 * (1 << math.min(6, _failures - 1))),
      );
      if (error is BobTvApiException &&
          error.retryAfter != null &&
          error.retryAfter! > wait) {
        wait = error.retryAfter!;
      }
      _retryAt = _now().toUtc().add(wait);
      _nextCheckAt = _retryAt;
      final code = error is BobTvApiException
          ? '${error.reason}:${error.statusCode ?? 0}'
          : error is FormatException
          ? 'invalid_epg_data'
          : 'epg_sync_failed';
      if (!_disposed) state.value = _status('failed', installed, error: code);
      return false;
    }
  }

  Future<void> requestGuideForRoute(
    String url, {
    String? epgChannelId,
    DateTime? programmeAt,
  }) async {
    if (_disposed) return;
    final now = _now().toUtc();
    if (epgChannelId != null) {
      // Not fetched yet is no reason to report the channel as lacking a guide.
      await loader.ensure(epgChannelId);
      if (_disposed) return;
      final at = programmeAt ?? now;
      final programmes = await database.getUpcomingProgrammes(
        epgChannelId: epgChannelId,
        at: at,
        limit: 2,
      );
      if (programmes.length == 2 &&
          !programmes.first.start.isAfter(at) &&
          programmes.first.stop.isAfter(at) &&
          programmes.last.start.isAfter(at)) {
        return;
      }
    }
    await _refreshRouteCatalog(now);
    final catalog = _routeCatalog;
    if (_disposed || catalog == null) return;
    ({String channel, String route})? match;
    for (final channel in catalog.channels) {
      for (final route in channel.routes.entries) {
        if (route.value.toString() != url) continue;
        if (match != null) return;
        match = (channel: channel.id, route: route.key);
      }
    }
    if (match == null) return;
    _requestedGuides.removeWhere((_, until) => !until.isAfter(now));
    if (_requestedGuides.containsKey(match.channel)) return;
    _requestedGuides[match.channel] = now.add(const Duration(minutes: 15));
    try {
      await api.requestEpgDiscovery(match.channel, match.route);
      _requestedGuides[match.channel] = now.add(const Duration(hours: 24));
    } catch (_) {
      // An unavailable discovery queue must never delay playback.
    }
  }

  Future<void> _refreshRouteCatalog(DateTime now) => _loadingRouteCatalog ??=
      _loadRouteCatalog(now).whenComplete(() => _loadingRouteCatalog = null);

  Future<void> _loadRouteCatalog(DateTime now) async {
    final load = loadRouteCatalog;
    if (load == null) return;
    if (_nextRouteCatalogCheck?.isAfter(now) != true) {
      try {
        final catalog = await load();
        if (catalog.id != 'bobtv-full-catalog-v1' || catalog.channels.isEmpty) {
          throw const FormatException('Invalid BobTV route catalog');
        }
        _routeCatalog = catalog;
        _nextRouteCatalogCheck = now.add(const Duration(minutes: 30));
      } catch (_) {
        // Route reference failures must not invalidate a valid guide.
        _nextRouteCatalogCheck = now.add(pollInterval);
      }
    }
  }

  Future<void> _bindUserRoutes(DateTime now) async {
    await _refreshRouteCatalog(now);
    if (!_disposed && _routeCatalog != null) {
      await ServerEpgBinding(database).reconcileUserRoutes(_routeCatalog!);
    }
  }

  ServerEpgSyncStatus _status(
    String phase,
    ServerEpgManifest? installed, {
    String? error,
  }) => ServerEpgSyncStatus(
    phase: phase,
    version: installed?.version,
    checkedAt: _now().toUtc(),
    coverageEnd: installed == null
        ? null
        : DateTime.fromMillisecondsSinceEpoch(
            installed.coverageEndUtc * 1000,
            isUtc: true,
          ),
    nextCheckAt: _nextCheckAt,
    error: error,
    attributions: _attributions,
  );

  void _schedule() {
    _timer?.cancel();
    if (!_started || _disposed) return;
    final delay = (_nextCheckAt ?? _now().add(pollInterval)).difference(_now());
    _timer = Timer(
      delay.isNegative ? Duration.zero : delay,
      () => unawaited(check()),
    );
  }

  /// Stop scheduling work and join every operation that can still use the DB.
  Future<void> shutdown() async {
    dispose();
    await Future.wait<Object?>([?_running, loader.idle()]);
  }

  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _timer?.cancel();
    _stopWaitingForChannels();
    loader.dispose();
    if (_ownsApi) api.close();
    state.dispose();
  }
}
