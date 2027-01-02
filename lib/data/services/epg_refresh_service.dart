import '../../core/server_egress.dart';
import '../../core/user_source_policy.dart';
import 'package:dio/io.dart';
import 'dart:io';
import 'dart:async';
import 'dart:convert';
import 'dart:typed_data' show BytesBuilder;

import 'package:drift/drift.dart';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../datasources/local/database.dart' as db;
import '../datasources/parsers/xmltv_parser.dart';
import '../datasources/remote/xtream_client.dart';
import '../models/server_epg_snapshot.dart';
import '../models/epg_title_rules.dart';
import '../../features/providers/provider_manager.dart';
import 'epg_ui_refresh.dart';
import 'local_epg_binding.dart';
import 'playlist_epg_sources.dart';

/// Visible progress of the user's own guide sources. Names are the labels the
/// user gave the sources; addresses and credentials are never included.
class EpgRefreshStatus {
  const EpgRefreshStatus({this.syncing = false, this.failed = const {}});
  final bool syncing;
  final Map<String, String> failed;
}

class EpgRefreshService {
  final db.AppDatabase _db;
  final _work = <Future<void>>{};
  final _downloads = <Dio>{};
  final _cancelDownloads = CancelToken();
  final _sourceRefreshes = <String, Future<void>>{};
  bool _stopping = false;
  Timer? _refreshTimer;
  Future<void>? _refreshing;
  final state = ValueNotifier(const EpgRefreshStatus());
  final _downloading = <String>{};
  final _failed = <String, String>{};
  Timer? _retryTimer;
  int _retryRounds = 0;
  EpgUiRefresh? _sourceWatch;

  void _publish() {
    if (_stopping) return;
    state.value = EpgRefreshStatus(
      syncing: _downloading.isNotEmpty,
      failed: Map.unmodifiable(_failed),
    );
  }

  Future<void> _refreshVisibly(String sourceId) async {
    _downloading.add(sourceId);
    _publish();
    try {
      await _refreshSource(sourceId);
      _failed.remove(sourceId);
    } catch (_) {
      if (!_stopping) {
        final source = (await _db.getAllEpgSources())
            .where((source) => source.id == sourceId && source.enabled)
            .firstOrNull;
        if (source != null) _failed[sourceId] = source.name;
      }
      rethrow;
    } finally {
      _downloading.remove(sourceId);
      _publish();
      _followFailures();
    }
  }

  /// Retry only what failed, backing off from 30 seconds to 15 minutes.
  void _followFailures() {
    if (_failed.isEmpty || _stopping) {
      _retryTimer?.cancel();
      _retryTimer = null;
      _retryRounds = 0;
      _sourceWatch?.dispose();
      _sourceWatch = null;
      return;
    }
    if (_refreshTimer == null) return;
    // Disabling or deleting a broken source clears its warning.
    _sourceWatch ??= EpgUiRefresh(
      _db.watchEpgChanges(),
      _dropRemovedFailures,
      debounce: const Duration(milliseconds: 300),
    );
    if (_retryTimer != null) return;
    final seconds = 30 * (1 << _retryRounds.clamp(0, 5));
    _retryTimer = Timer(Duration(seconds: seconds.clamp(30, 900)), () {
      _retryTimer = null;
      _retryRounds++;
      unawaited(_retryFailed());
    });
  }

  Future<void> _dropRemovedFailures() async {
    if (_stopping) return;
    final enabled = (await _db.getAllEpgSources())
        .where((source) => source.enabled)
        .map((source) => source.id)
        .toSet();
    final before = _failed.length;
    _failed.removeWhere((id, _) => !enabled.contains(id));
    if (_failed.length == before) return;
    _publish();
    _followFailures();
  }

  /// Manual retry of every failed source, starting a fresh backoff.
  Future<void> retryFailed() {
    _retryTimer?.cancel();
    _retryTimer = null;
    _retryRounds = 0;
    return _retryFailed();
  }

  Future<void> _retryFailed() async {
    await _track(_dropRemovedFailures);
    for (final id in _failed.keys.toList()) {
      if (_stopping) return;
      try {
        await refreshSource(id);
      } catch (error) {
        debugPrint('[EPG] Guide retry failed: ${error.runtimeType}');
      }
    }
  }

  /// Keep XMLTV current while the player remains open, including fullscreen.
  /// Each check respects the refresh interval configured for that source.
  void startAutomaticRefresh({
    Duration checkEvery = const Duration(minutes: 15),
  }) {
    if (_stopping || _refreshTimer != null) return;
    if (checkEvery <= Duration.zero) throw ArgumentError.value(checkEvery);
    _refreshTimer = Timer.periodic(checkEvery, (_) {
      unawaited(
        refreshAllSources().catchError((Object error) {
          debugPrint(
            '[EPG] Automatic refresh unavailable: ${error.runtimeType}',
          );
        }),
      );
    });
  }

  bool get stopping => _stopping;

  Future<void> _track(Future<void> Function() operation) {
    if (_stopping) return Future.value();
    final work = Future<void>.sync(operation);
    _work.add(work);
    return work.whenComplete(() => _work.remove(work));
  }

  Future<void> shutdown() async {
    _stopping = true;
    _refreshTimer?.cancel();
    _refreshTimer = null;
    _retryTimer?.cancel();
    _retryTimer = null;
    _sourceWatch?.dispose();
    _sourceWatch = null;
    // Interrupt outstanding requests even while waiting for the first byte.
    // An import that already owns a database transaction is still joined.
    if (!_cancelDownloads.isCancelled) _cancelDownloads.cancel();
    for (final dio in _downloads.toList()) {
      dio.close(force: true);
    }
    await Future.wait(
      _work.toList().map((work) => work.catchError((Object _) {})),
    );
  }

  static const chinaSourceId = 'hotel-cn-epg';
  static const chinaSourceName = '中国电视节目表';
  static const chinaSourceUrl = 'https://epg.zsdc.eu.org/t.xml.gz';
  static const extendedChinaSourceId = 'hotel-cn-epg-extended';
  static const extendedChinaSourceName = '中国扩展节目表';
  static const extendedChinaSourceUrl = 'https://epg.112114.xyz/pp.xml';

  EpgRefreshService(this._db);

  /// Refresh a single EPG source by ID.
  Future<void> refreshSource(String sourceId) => _sourceRefreshes.putIfAbsent(
    sourceId,
    () => _track(() => _refreshVisibly(sourceId)).whenComplete(() {
      _sourceRefreshes.remove(sourceId);
    }),
  );

  Future<void> _refreshSource(String sourceId) async {
    final sources = await _db.getAllEpgSources();
    if (_stopping) return;
    final source = sources.firstWhere((s) => s.id == sourceId);
    final xtream = PlaylistEpgSources.isXtream(sourceId);
    Map<String, String>? credentials;
    if (xtream) {
      final owner = PlaylistEpgSources.providerOf(sourceId);
      final provider = (await _db.getAllProviders())
          .where((entry) => entry.id == owner && entry.type == 'xtream')
          .firstOrNull;
      final base = Uri.tryParse(provider?.url ?? '');
      if (base == null ||
          provider?.username == null ||
          provider?.password == null ||
          XtreamClient.endpoint(base, 'xmltv.php').toString() != source.url) {
        throw StateError('Xtream guide owner changed');
      }
      credentials = {
        'username': provider!.username!,
        'password': provider.password!,
      };
      if (_stopping) return;
    }
    debugPrint('[EPG] Refreshing guide');

    // Download XMLTV data
    final dio = ServerEgress.dio(
      BaseOptions(
        extra: {'egressKind': 'epg'},
        headers: {'User-Agent': 'BobTV/1.0'},
      ),
    );
    if (sourceId.startsWith('user:')) {
      dio.httpClientAdapter = IOHttpClientAdapter(
        createHttpClient: ServerEgress.createUserSourceClient,
      );
    }
    _downloads.add(dio);
    try {
      final List<int> bytes;
      if (PlaylistEpgSources.contains(sourceId)) {
        final response = await dio
            .get<ResponseBody>(
              source.url,
              cancelToken: _cancelDownloads,
              queryParameters: credentials,
              options: Options(
                responseType: ResponseType.stream,
                receiveTimeout: const Duration(seconds: 15),
                followRedirects: !xtream,
                maxRedirects: 3,
              ),
            )
            .timeout(const Duration(seconds: 25));
        bytes = await _collectGuideBytes(
          response.data!.stream,
        ).timeout(const Duration(seconds: 25));
      } else {
        final response = await dio.get<List<int>>(
          source.url,
          cancelToken: _cancelDownloads,
          options: Options(responseType: ResponseType.bytes),
        );
        bytes = response.data!;
      }
      if (_stopping) return;
      debugPrint('[EPG] Downloaded ${bytes.length} bytes');

      // Decompress + parse in background isolate to avoid ANR
      final result = await compute(
        _decompressAndParse,
        _DecompressParseArgs(bytes, sourceId),
      );
      debugPrint(
        '[EPG] Parsed ${result.channels.length} channels, ${result.programmes.length} programmes, skipped ${result.rejectedProgrammes} invalid records',
      );
      if (!_stopping) await importParsed(sourceId, result);
    } on DioException {
      if (xtream) throw StateError('Xtream guide unavailable');
      rethrow;
    } finally {
      _downloads.remove(dio);
      dio.close();
    }
  }

  /// Validate before changing cache; readers only see a complete committed guide.
  /// This importer is shared groundwork for the future server-version receiver.
  Future<void> importParsed(
    String sourceId,
    XmltvResult result, {
    DateTime? at,
  }) => _track(() => _importParsed(sourceId, result, at: at));

  Future<void> _importParsed(
    String sourceId,
    XmltvResult result, {
    DateTime? at,
  }) async {
    final now = at ?? DateTime.now();
    if (result.channels.isEmpty ||
        result.programmes.isEmpty ||
        !result.programmes.any((p) => p.stop.isAfter(now))) {
      throw const FormatException(
        'EPG is empty or contains only expired programmes',
      );
    }
    final channelIds = result.channels.map((c) => c.id).toSet();
    if (result.channels.any((c) => c.sourceId != sourceId || c.id.isEmpty) ||
        result.programmes.any(
          (p) =>
              p.sourceId != sourceId ||
              !channelIds.contains(p.channelId) ||
              p.title.trim().isEmpty ||
              !p.stop.isAfter(p.start),
        )) {
      throw const FormatException(
        'EPG source or programme identity is invalid',
      );
    }
    // Server snapshots have already filtered rows together with their identities.
    final programmes = result.programmes;
    final rejected = sourceId == serverEpgSourceId
        ? const <int>{}
        : rejectedEpgRows(programmes);
    final accepted = rejected.isEmpty ? programmes : programmes.toList();
    removeEpgRows(accepted, rejected);
    if (!accepted.any((p) => p.stop.isAfter(now))) {
      throw const FormatException('No usable EPG after title filtering');
    }
    await _db.transaction(() async {
      if (!(await _db.getAllEpgSources()).any(
        (source) => source.id == sourceId,
      )) {
        throw StateError('EPG source no longer exists');
      }
      final channelCompanions = result.channels.map((c) {
        return db.EpgChannelsCompanion.insert(
          id: '${sourceId}_${c.id}',
          sourceId: sourceId,
          channelId: c.id,
          displayName: c.primaryName,
          iconUrl: Value(
            PlaylistEpgSources.contains(sourceId) ? null : c.iconUrl,
          ),
        );
      }).toList();
      await _db.upsertEpgChannels(channelCompanions);

      // Replacing programmes, channel metadata and refresh time is one commit.
      await _db.deleteEpgProgrammesForSource(sourceId);
      final programmeCompanions = accepted.map((p) {
        return db.EpgProgrammesCompanion.insert(
          epgChannelId: '${sourceId}_${p.channelId}',
          sourceId: sourceId,
          title: p.title,
          description: Value(p.description),
          category: Value(p.category),
          subtitle: Value(p.subtitle),
          episodeNum: Value(p.episodeNum),
          start: p.start,
          stop: p.stop,
        );
      }).toList();
      if (programmeCompanions.isNotEmpty) {
        // Insert in batches of 5000 to avoid blocking the main thread
        for (var i = 0; i < programmeCompanions.length; i += 5000) {
          final end = (i + 5000).clamp(0, programmeCompanions.length);
          await _db.insertEpgProgrammes(programmeCompanions.sublist(i, end));
          // Yield to the event loop between batches
          await Future<void>.delayed(Duration.zero);
        }
      }

      await _db.updateEpgSourceRefreshTime(sourceId);
      await LocalEpgBinding(_db).reconcile(at: now);
    });
  }

  /// Refresh all enabled XMLTV sources according to their configured interval.
  Future<void> refreshAllSources({bool force = false}) =>
      _refreshing ??= _track(
        () => _refreshAllSources(force: force),
      ).whenComplete(() => _refreshing = null);

  Future<void> _refreshAllSources({bool force = false}) async {
    if (UserSourcePolicy.enabled && !await _db.hasPlayableChannels()) return;
    final sources = await _db.getAllEpgSources();
    final now = DateTime.now();
    for (final source in sources.where((s) => s.enabled)) {
      if (_stopping) return;
      // This source is version-driven; it must never enter the XMLTV/4h path.
      if (source.id == serverEpgSourceId) continue;
      if (UserSourcePolicy.enabled &&
          (source.id == chinaSourceId || source.id == extendedChinaSourceId)) {
        continue;
      }
      if (!force &&
          source.lastRefresh != null &&
          now.difference(source.lastRefresh!) <
              Duration(hours: source.refreshIntervalHours.clamp(1, 168))) {
        debugPrint(
          '[EPG] Skipping ${source.name} — refreshed ${now.difference(source.lastRefresh!).inMinutes}m ago',
        );
        continue;
      }
      try {
        await refreshSource(source.id);
      } catch (e) {
        debugPrint('[EPG] Guide refresh failed: ${e.runtimeType}');
      }
    }
    if (!_stopping) await LocalEpgBinding(_db).reconcile();
  }

  /// Ensure the hotel TV build has a Chinese XMLTV source.
  Future<void> addDefaultSources() => _track(_addDefaultSources);

  Future<void> _addDefaultSources() async {
    if (UserSourcePolicy.enabled) return;
    final existing = await _db.getAllEpgSources();
    // Seed only an unconfigured installation. Existing global, custom and
    // disabled sources belong to the user and must remain unchanged.
    if (existing.any((source) => source.id != serverEpgSourceId)) return;

    final existingUrls = existing.map((source) => source.url).toSet();
    if (!existingUrls.contains(chinaSourceUrl)) {
      await _insertSource(
        id: chinaSourceId,
        name: chinaSourceName,
        url: chinaSourceUrl,
      );
    }
    if (!existingUrls.contains(extendedChinaSourceUrl)) {
      await _insertSource(
        id: extendedChinaSourceId,
        name: extendedChinaSourceName,
        url: extendedChinaSourceUrl,
      );
    }
  }

  /// Delete all existing sources and re-add defaults.
  Future<void> resetToDefaultSources() async {
    if (UserSourcePolicy.enabled) return;
    final existing = await _db.getAllEpgSources();
    for (final s in existing) {
      if (!PlaylistEpgSources.contains(s.id)) await _db.deleteEpgSource(s.id);
    }
    await _insertDefaults();
  }

  Future<void> _insertDefaults() async {
    await _insertSource(
      id: chinaSourceId,
      name: chinaSourceName,
      url: chinaSourceUrl,
    );
    await _insertSource(
      id: extendedChinaSourceId,
      name: extendedChinaSourceName,
      url: extendedChinaSourceUrl,
    );
  }

  Future<void> _insertSource({
    required String id,
    required String name,
    required String url,
  }) async {
    await _db.upsertEpgSource(
      db.EpgSourcesCompanion.insert(
        id: id,
        name: name,
        url: url,
        enabled: const Value(true),
        refreshIntervalHours: const Value(4),
      ),
    );
  }
}

final epgRefreshServiceProvider = Provider<EpgRefreshService>((ref) {
  final service = EpgRefreshService(ref.watch(databaseProvider));
  service.startAutomaticRefresh();
  ref.onDispose(() => unawaited(service.shutdown()));
  return service;
});

/// Args for the background isolate (must be serializable).
class _DecompressParseArgs {
  final List<int> bytes;
  final String sourceId;
  const _DecompressParseArgs(this.bytes, this.sourceId);
}

/// Top-level function for compute() — runs decompression + XML parsing off the main thread.
Future<List<int>> _collectGuideBytes(Stream<List<int>> stream) async {
  const limit = 32 * 1024 * 1024;
  final bytes = BytesBuilder(copy: false);
  await for (final chunk in stream) {
    if (bytes.length + chunk.length > limit) {
      throw const FormatException('EPG response exceeds the size limit');
    }
    bytes.add(chunk is Uint8List ? chunk : Uint8List.fromList(chunk));
  }
  return bytes.takeBytes();
}

Future<XmltvResult> _decompressAndParse(_DecompressParseArgs args) async {
  List<int> decompressed;
  if (PlaylistEpgSources.contains(args.sourceId)) {
    final bytes = args.bytes;
    final gzipped = bytes.length > 2 && bytes[0] == 0x1f && bytes[1] == 0x8b;
    decompressed = gzipped
        ? await _collectGuideBytes(
            gzip.decoder.bind(Stream.fromIterable(_compressedChunks(bytes))),
          )
        : bytes;
  } else {
    try {
      decompressed = gzip.decode(args.bytes);
    } catch (_) {
      decompressed = args.bytes;
    }
  }
  final xmlContent = utf8.decode(decompressed, allowMalformed: true);
  return XmltvParser().parse(xmlContent, sourceId: args.sourceId);
}

Iterable<List<int>> _compressedChunks(List<int> bytes) sync* {
  const chunkSize = 16 * 1024;
  for (var offset = 0; offset < bytes.length; offset += chunkSize) {
    yield bytes.sublist(offset, (offset + chunkSize).clamp(0, bytes.length));
  }
}
