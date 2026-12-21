import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:drift/drift.dart';
import 'package:flutter/foundation.dart';

import '../datasources/local/database.dart' as db;
import '../models/server_epg_snapshot.dart';
import 'bobtv_api_client.dart';

/// Marks a database whose channel list is current and whose programmes are
/// fetched per channel, in place of the version of a complete import.
const serverEpgOnDemand = 'on-demand';

/// Fetches the programmes of channels that are being shown and keeps them.
///
/// A stored channel is asked for again only once it has run out, or once it is
/// old enough for the broadcaster to have changed it, and never while the server
/// still serves the publication it came from.
class ServerEpgProgrammeLoader implements db.ProgrammeLoader {
  ServerEpgProgrammeLoader(
    this.database,
    this.api, {
    DateTime Function()? now,
    Future<ServerEpgProgrammes> Function(Map<String, Object>)? decode,
    this.gather = const Duration(milliseconds: 60),
  }) : _now = now ?? DateTime.now,
       _decode =
           decode ??
           ((message) => compute(decodeServerEpgProgrammes, message)) {
    database.programmeLoader = this;
  }

  static const batchSize = 48;
  static const maxAge = Duration(hours: 6);

  /// Ended programmes stay for the guide's look back, as long as the server's.
  static const history = Duration(hours: 48);
  static const _recheck = Duration(minutes: 5);
  static const _prefix = '${serverEpgSourceId}_';

  final db.AppDatabase database;
  final BobTvApiClient api;
  final Duration gather;
  final DateTime Function() _now;
  final Future<ServerEpgProgrammes> Function(Map<String, Object>) _decode;
  final _queue = <String>{};
  final _settledUntil = <String, DateTime>{};
  final _waiting = <String, Completer<void>>{};
  Timer? _timer;
  DateTime? _retryAt;
  int _failures = 0;
  bool _running = false, _disposed = false;

  @override
  void need(String epgChannelId) {
    if (_disposed || !epgChannelId.startsWith(_prefix)) return;
    final id = epgChannelId.substring(_prefix.length);
    if (_settledUntil[id]?.isAfter(_now()) == true || !_queue.add(id)) return;
    _schedule();
  }

  @override
  Future<void> ensure(
    String epgChannelId, {
    Duration timeout = const Duration(seconds: 5),
  }) async {
    need(epgChannelId);
    if (_disposed || !epgChannelId.startsWith(_prefix)) return;
    final id = epgChannelId.substring(_prefix.length);
    if (_settledUntil[id]?.isAfter(_now()) == true) return;
    if (_retryAt?.isAfter(_now()) == true) return;
    await (_waiting[id] ??= Completer<void>()).future.timeout(
      timeout,
      onTimeout: () {},
    );
  }

  /// The channel list or the active publication changed, so look again.
  void changed() {
    _settledUntil.clear();
    if (!_disposed) database.announceProgrammes(const {});
  }

  /// A new network may work at once, whatever the last one did.
  void retryNow() {
    _retryAt = null;
    _failures = 0;
    _timer?.cancel();
    if (_queue.isNotEmpty) _schedule();
  }

  /// Removes what has expired; also run without a connection.
  Future<void> evict() async {
    final before = _seconds(_now().subtract(history));
    await database.transaction(() async {
      await database.customStatement(
        'DELETE FROM epg_programmes WHERE source_id=? AND stop<?',
        [serverEpgSourceId, before],
      );
      await database.customStatement(
        'DELETE FROM server_epg_programme_identities WHERE stop_utc<?',
        [before],
      );
      await database.customStatement(
        'DELETE FROM server_epg_programme_cache WHERE coverage_end<?',
        [before],
      );
    });
  }

  void _schedule() {
    if (_disposed || _running || _timer?.isActive == true) return;
    final wait = _retryAt?.difference(_now()) ?? Duration.zero;
    _timer = Timer(wait > gather ? wait : gather, () => unawaited(_drain()));
  }

  Future<void> _drain() async {
    if (_disposed || _running) return;
    _running = true;
    try {
      while (_queue.isNotEmpty && !_disposed) {
        final batch = _queue.take(batchSize).toList();
        try {
          await _load(batch);
          _failures = 0;
          _retryAt = null;
          _queue.removeAll(batch);
          _finish(batch);
        } catch (error) {
          if (_disposed) return;
          var wait = Duration(seconds: 15 * (1 << math.min(6, _failures++)));
          final asked = error is BobTvApiException ? error.retryAfter : null;
          if (asked != null && asked > wait) wait = asked;
          _retryAt = _now().add(wait);
          // Keep the last screens' worth; what is shown later asks again.
          while (_queue.length > 4 * batchSize) {
            _queue.remove(_queue.first);
          }
          _finish(_waiting.keys.toList());
          return;
        }
      }
    } finally {
      _running = false;
      if (_queue.isNotEmpty) _schedule();
    }
  }

  void _finish(Iterable<String> ids) {
    for (final id in ids) {
      _waiting.remove(id)?.complete();
    }
  }

  static int _seconds(DateTime at) => at.millisecondsSinceEpoch ~/ 1000;

  Future<void> _load(List<String> ids) async {
    final now = _now();
    final at = _seconds(now);
    void settle(String id, DateTime until) => _settledUntil[id] = until;
    final marks = List.filled(ids.length, '?').join(',');
    final rows = await database
        .customSelect(
          '''
      SELECT i.channel_id,i.metadata,c.version AS cached_version,c.fetched_at,
        c.last_start,json_extract(r.manifest,'\$.version') AS active_version
      FROM server_epg_identities i
      JOIN server_epg_programme_identity_version v ON v.id=1 AND v.version=?
      JOIN epg_sources e ON e.id=? AND e.enabled=1
      LEFT JOIN server_epg_receipt r ON r.id=1
      LEFT JOIN server_epg_programme_cache c ON c.channel_id=i.channel_id
      WHERE i.channel_id IN ($marks)
    ''',
          variables: [
            const Variable(serverEpgOnDemand),
            const Variable(serverEpgSourceId),
            for (final id in ids) Variable(id),
          ],
        )
        .get();
    final wanted = <String, Map<String, dynamic>>{};
    final known = <String>{};
    for (final row in rows) {
      final id = row.read<String>('channel_id');
      known.add(id);
      final fetched = row.readNullable<int>('fetched_at');
      final version = row.readNullable<String>('cached_version');
      if (fetched != null) {
        final expires = math.min(
          fetched + maxAge.inSeconds,
          row.read<int>('last_start'),
        );
        if (expires > at) {
          settle(id, now.add(Duration(seconds: expires - at)));
          continue;
        }
        if (version == row.readNullable<String>('active_version')) {
          settle(id, now.add(_recheck));
          continue;
        }
      }
      wanted[id] =
          jsonDecode(row.read<String>('metadata')) as Map<String, dynamic>;
    }
    // Not listed, or no channel list yet: changed() asks again after a sync.
    for (final id in ids) {
      if (!known.contains(id)) settle(id, now.add(_recheck));
    }
    if (wanted.isEmpty) return;

    final sources = {for (final i in wanted.values) i['sourceId'] as String};
    final credits = await database
        .customSelect(
          'SELECT metadata FROM server_epg_attributions WHERE source_id IN '
          '(${List.filled(sources.length, '?').join(',')})',
          variables: [for (final source in sources) Variable(source)],
        )
        .get();
    final bytes = await api.downloadEpgProgrammes(wanted.keys);
    if (_disposed) return;
    final loaded = await _decode({
      'bytes': bytes,
      'nowUtc': at,
      'identities': wanted,
      'attributions': [
        for (final row in credits) jsonDecode(row.read<String>('metadata')),
      ],
    });
    if (_disposed) return;
    await database.transaction(() async {
      for (final id in loaded.channels.keys) {
        await _store(id, loaded.channels[id]!, loaded.version, at);
      }
    });
    for (final id in wanted.keys) {
      final channel = loaded.channels[id];
      final expires = channel == null
          ? 0
          : math.min(at + maxAge.inSeconds, channel.lastStart);
      settle(
        id,
        expires > at + _recheck.inSeconds
            ? now.add(Duration(seconds: expires - at))
            : now.add(_recheck),
      );
    }
    if (loaded.channels.isNotEmpty) {
      database.announceProgrammes({
        for (final id in loaded.channels.keys) '$_prefix$id',
      });
    }
  }

  Future<void> _store(
    String id,
    ServerEpgChannelProgrammes channel,
    String version,
    int at,
  ) async {
    final epgId = '$_prefix$id';
    await database.customStatement(
      'DELETE FROM epg_programmes WHERE epg_channel_id=?',
      [epgId],
    );
    await database.customStatement(
      'DELETE FROM server_epg_programme_identities WHERE channel_id=?',
      [epgId],
    );
    // Written without a table-wide notice: announceProgrammes names the
    // channels, so screens need not rebuild every mapping for each of them.
    await database.batch((batch) {
      for (final programme in channel.programmes) {
        batch.customStatement(
          'INSERT INTO epg_programmes(epg_channel_id,source_id,title,start,stop) '
          'VALUES(?,?,?,?,?)',
          [
            epgId,
            serverEpgSourceId,
            programme.title,
            _seconds(programme.start),
            _seconds(programme.stop),
          ],
        );
      }
      for (final identity in channel.identities) {
        batch.customStatement(
          'INSERT INTO server_epg_programme_identities VALUES(?,?,?,?)',
          [
            epgId,
            identity['startUtc'],
            identity['stopUtc'],
            jsonEncode(identity),
          ],
        );
      }
    });
    await database.customStatement(
      'INSERT OR REPLACE INTO server_epg_programme_cache VALUES(?,?,?,?,?)',
      [id, version, at, channel.lastStart, channel.coverageEnd],
    );
  }

  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _timer?.cancel();
    if (identical(database.programmeLoader, this)) {
      database.programmeLoader = null;
    }
    _finish(_waiting.keys.toList());
  }

  /// Wait for work that may still use the database.
  Future<void> idle() async {
    while (_running) {
      await Future<void>.delayed(const Duration(milliseconds: 5));
    }
  }
}
