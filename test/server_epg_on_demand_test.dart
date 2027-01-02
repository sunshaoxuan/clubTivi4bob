import 'dart:convert';
import 'dart:io';

import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/data/models/catalog_epg_identity.dart';
import 'package:clubtivi/data/models/server_epg_snapshot.dart';
import 'package:clubtivi/data/services/bobtv_api_client.dart';
import 'package:clubtivi/data/services/server_epg_programme_loader.dart';
import 'package:clubtivi/data/services/server_epg_sync_service.dart';
import 'package:crypto/crypto.dart';
import 'package:drift/native.dart';
import 'package:flutter_test/flutter_test.dart';

// Authored schedules only; nothing here is a real broadcast guide.
final _at = DateTime.utc(2026, 10, 16, 6);
int get _epoch => _at.millisecondsSinceEpoch ~/ 1000;
String _epg(String id) => '${serverEpgSourceId}_$id';

class _Server extends BobTvApiClient {
  _Server(int count) {
    ids = [for (var i = 0; i < count; i++) 'channel-$i'];
  }
  late List<String> ids;
  final sources = <String, String>{};
  final invalid = <String>{};
  final titles = <(String, int), String>{};
  int edition = 1, hours = 24, manifests = 0, lists = 0, snapshots = 0;
  bool perChannel = true;
  DateTime generatedAt = _at;
  Object? error;
  final requests = <List<String>>[];

  Map<String, dynamic> _channel(String id) => {
    'id': id,
    'name': 'Name $id',
    'sourceId': sources[id] ?? 'source',
    'originalChannelId': 'original-$id',
    'confidence': 1.0,
    'catalogIdentityHash': catalogEpgIdentityHash({
      'id': id,
      'name': 'Name $id',
    }),
  };
  List<Map<String, dynamic>> _rows(String id) {
    final from = generatedAt.millisecondsSinceEpoch ~/ 1000 - 1800;
    return [
      for (var i = 0; i < hours; i++)
        {
          'channelId': id,
          'sourceId': sources[id] ?? 'source',
          'originalChannelId': 'original-$id',
          'title': invalid.contains(id)
              ? ''
              : titles[(id, i)] ?? '$id edition $edition $i',
          'startUtc': from + i * 3600,
          'stopUtc': from + (i + 1) * 3600,
          'provenance': {'approval': 'fixture'},
        },
    ];
  }

  String get version =>
      'epg-${sha256.convert(utf8.encode('edition $edition'))}';
  List<int> get _list => gzip.encode(
    utf8.encode(
      jsonEncode({
        'schemaVersion': 1,
        'channels': [for (final id in ids) _channel(id)],
        'dataAttributions': <Object>[],
      }),
    ),
  );
  List<int> get _whole => gzip.encode(
    utf8.encode(
      jsonEncode({
        'schemaVersion': 1,
        'version': version,
        'channels': [for (final id in ids) _channel(id)],
        'programmes': [for (final id in ids) ..._rows(id)],
      }),
    ),
  );

  @override
  Future<ServerEpgManifest?> fetchEpgManifest() async {
    manifests++;
    if (error != null) throw error!;
    final whole = _whole, hash = sha256.convert(whole).toString();
    final rows = _rows(ids.first);
    return ServerEpgManifest.parse(<String, dynamic>{
      'schemaVersion': 1,
      'version': version,
      'sha256': hash,
      'snapshotUrl': '/api/v1/epg/snapshots/$hash.json.gz',
      'compressedBytes': whole.length,
      if (perChannel)
        'channelList': {
          'sha256': sha256.convert(_list).toString(),
          'compressedBytes': _list.length,
        },
      'channelCount': ids.length,
      'programmeCount': ids.length * hours,
      'generatedAt': generatedAt.toIso8601String(),
      'coverageStartUtc': rows.first['startUtc'],
      'coverageEndUtc': rows.last['stopUtc'],
    });
  }

  @override
  Future<List<int>> downloadEpgChannelList(ServerEpgManifest manifest) async {
    lists++;
    return _list;
  }

  @override
  Future<List<int>> downloadEpgSnapshot(ServerEpgManifest manifest) async {
    snapshots++;
    return _whole;
  }

  @override
  Future<List<int>> downloadEpgProgrammes(Iterable<String> channelIds) async {
    requests.add(channelIds.toList());
    if (error != null) throw error!;
    return gzip.encode(
      utf8.encode(
        jsonEncode({
          'schemaVersion': 1,
          'version': version,
          'programmes': {
            for (final id in channelIds)
              if (ids.contains(id)) id: _rows(id),
          },
        }),
      ),
    );
  }
}

void main() {
  late db.AppDatabase database;
  late _Server server;
  late ServerEpgSyncService service;
  late DateTime clock;

  ServerEpgSyncService create() => ServerEpgSyncService(
    requirePlayableChannels: false,
    database: database,
    api: server,
    now: () => clock,
    decode: decodeServerEpg,
    decodeChannels: decodeServerEpgChannels,
    decodeProgrammes: decodeServerEpgProgrammes,
  );
  setUp(() {
    database = db.AppDatabase.forTesting(NativeDatabase.memory());
    server = _Server(60);
    clock = _at;
    service = create();
  });
  tearDown(() async {
    await service.shutdown();
    await database.close();
  });

  Future<List<db.EpgProgramme>> shown(String id) async {
    await service.loader.ensure(_epg(id));
    return database.getUpcomingProgrammes(epgChannelId: _epg(id), at: clock);
  }

  Future<int> count(String table) async =>
      (await database
              .customSelect('SELECT count(*) AS n FROM $table')
              .getSingle())
          .read<int>('n');

  for (final perChannel in [true, false]) {
    test(
      'filters templates with matching identity rows, perChannel=$perChannel',
      () async {
        server.perChannel = perChannel;
        server.titles.addAll({
          ('channel-3', 0): 'Movies - Late Night',
          ('channel-3', 1): 'Movies - Overnight Re-run',
          ('channel-3', 2): 'Movies - Early Morning',
          ('channel-3', 3): 'Late Night',
          ('channel-3', 4): 'TBA',
          ('channel-4', 0): 'Movies - Late Night',
        });
        expect(await service.check(), isTrue);
        expect((await shown('channel-3')).first.title, 'Late Night');
        expect((await shown('channel-4')).first.title, 'Movies - Late Night');
        final n = (perChannel ? 2 : 60) * 24 - 4;
        expect(await count('epg_programmes'), n);
        expect(await count('server_epg_programme_identities'), n);
      },
    );
  }

  test('only shown channels are fetched, once, and announced', () async {
    expect(await service.check(), isTrue);
    expect((server.lists, server.snapshots), (1, 0));
    expect(await count('epg_channels'), 60);
    expect(await count('epg_programmes'), 0);

    final arrived = database.programmeArrivals.first;
    // Reading an unfetched channel is what asks for it.
    expect(
      await database.getUpcomingProgrammes(
        epgChannelId: _epg('channel-3'),
        at: clock,
      ),
      isEmpty,
    );
    expect(await arrived, {_epg('channel-3')});
    expect((await shown('channel-3')).first.title, 'channel-3 edition 1 0');
    for (var i = 0; i < 5; i++) {
      await shown('channel-3');
    }
    expect(server.requests, [
      ['channel-3'],
    ]);
    expect(await count('epg_programmes'), 24);
    expect(await count('server_epg_programme_identities'), 24);
  });

  test('stored programmes serve the next start without a connection', () async {
    await service.check();
    await shown('channel-1');
    await service.shutdown();
    server = _Server(60)..error = const SocketException('offline');
    service = create();
    await service.check();
    expect(await shown('channel-1'), hasLength(3));
    expect(server.requests, isEmpty);
  });

  test('a new publication alone refetches nothing until expiry', () async {
    await service.check();
    await shown('channel-1');
    server
      ..edition = 2
      ..generatedAt = clock = _at.add(const Duration(minutes: 30));
    expect(await service.check(forceVersionCheck: true), isFalse);
    await shown('channel-1');
    expect((server.lists, server.requests.length), (1, 1));

    server.generatedAt = clock = _at.add(const Duration(hours: 7));
    server.edition = 3;
    await service.check(forceVersionCheck: true);
    expect((await shown('channel-1')).first.title, 'channel-1 edition 3 0');
    expect((server.lists, server.requests.length), (1, 2));
    // Replaced, not added to.
    expect(await count('epg_programmes'), 24);
  });

  test('programmes that ran out are fetched before their age limit', () async {
    server.hours = 3;
    await service.check();
    await shown('channel-1');
    clock = _at.add(const Duration(hours: 2));
    server
      ..edition = 2
      ..generatedAt = clock;
    await service.check(forceVersionCheck: true);
    expect((await shown('channel-1')).first.title, 'channel-1 edition 2 0');
  });

  test('an old copy of the active publication is not fetched again', () async {
    await service.check();
    await shown('channel-1');
    clock = _at.add(const Duration(hours: 7));
    service.loader.changed();
    await shown('channel-1');
    expect(server.requests, hasLength(1));
  });

  test('expired programmes are removed, also while offline', () async {
    await service.check();
    await shown('channel-1');
    server.error = const SocketException('offline');
    clock = _at.add(const Duration(days: 2, hours: 12));
    await service.check(forceVersionCheck: true);
    expect(await count('epg_programmes'), lessThan(24));
    clock = _at.add(const Duration(days: 4));
    await service.retry();
    expect(await count('epg_programmes'), 0);
    expect(await count('server_epg_programme_identities'), 0);
    expect(await count('server_epg_programme_cache'), 0);
    expect(await count('epg_channels'), 60);
  });

  test('many channels are gathered into bounded requests', () async {
    await service.check();
    for (final id in server.ids) {
      service.loader.need(_epg(id));
    }
    await service.loader.ensure(_epg(server.ids.last));
    expect([for (final r in server.requests) r.length], [48, 12]);
  });

  test('one invalid channel does not cost the others theirs', () async {
    server.invalid.add('channel-1');
    await service.check();
    service.loader.need(_epg('channel-1'));
    expect(await shown('channel-2'), hasLength(3));
    expect(await shown('channel-1'), isEmpty);
    expect(server.requests, hasLength(1));
  });

  test('a failure waits, then the shown channel is fetched', () async {
    await service.check();
    server.error = const BobTvApiException(
      'epg_programmes_status',
      statusCode: 503,
    );
    expect(await shown('channel-1'), isEmpty);
    expect(await shown('channel-1'), isEmpty);
    expect(server.requests, hasLength(1));
    server.error = null;
    final arrived = database.programmeArrivals.first;
    service.loader.retryNow();
    await arrived;
    expect(await shown('channel-1'), hasLength(3));
  });

  test('a changed list drops moved and removed channels only', () async {
    await service.check();
    for (final id in ['channel-1', 'channel-2', 'channel-3']) {
      await shown(id);
    }
    server.ids.remove('channel-1');
    server.sources['channel-2'] = 'other';
    server.edition = 2;
    expect(await service.check(forceVersionCheck: true), isTrue);
    final left = await database
        .customSelect(
          'SELECT DISTINCT epg_channel_id AS id FROM epg_programmes',
        )
        .get();
    expect([for (final r in left) r.read<String>('id')], [_epg('channel-3')]);
    expect((await shown('channel-2')).first.title, 'channel-2 edition 2 0');
    expect(await shown('channel-1'), isEmpty);
    expect(server.requests.last, ['channel-2']);
  });

  test('a complete guide from an earlier version is kept in use', () async {
    server.perChannel = false;
    await service.check();
    expect((server.snapshots, await count('epg_programmes')), (1, 60 * 24));
    server.perChannel = true;
    expect(await service.check(forceVersionCheck: true), isTrue);
    expect(await count('epg_programmes'), 60 * 24);
    expect(await shown('channel-9'), hasLength(3));
    expect((server.snapshots, server.requests.length), (1, 0));
  });

  test('a server without channel lists still provides the guide', () async {
    await service.check();
    await shown('channel-1');
    server.perChannel = false;
    expect(await service.check(forceVersionCheck: true), isTrue);
    expect(await count('epg_programmes'), 60 * 24);
    expect(await count('server_epg_programme_cache'), 0);
    await shown('channel-1');
    expect(server.requests, hasLength(1));
  });

  test('listed channels are known to have a guide before fetching', () async {
    await service.check();
    await shown('channel-1');
    final ends = await database.getServerGuideEnds();
    expect(ends, hasLength(60));
    expect(ends[_epg('channel-2')]!.toUtc(), _at.add(const Duration(hours: 6)));
    expect(
      ends[_epg('channel-1')]!.millisecondsSinceEpoch ~/ 1000,
      _epoch - 1800 + 24 * 3600,
    );
  });

  test('a disabled guide fetches nothing', () async {
    await service.check();
    await database.customStatement('UPDATE epg_sources SET enabled=0');
    expect(await shown('channel-1'), isEmpty);
    expect(server.requests, isEmpty);
  });

  test('reads what the Python publisher wrote', () async {
    final fixture =
        jsonDecode(
              File('test/fixtures/server_epg_contract.json').readAsStringSync(),
            )
            as Map<String, dynamic>;
    final version = (fixture['versions'] as List).first as Map<String, dynamic>;
    final id = (fixture['catalogIdentity'] as Map)['id'] as String;
    expect(
      version['channelKey'],
      sha256.convert(utf8.encode(id)).toString().substring(0, 32),
    );
    final list = await decodeServerEpgChannels({
      'bytes': base64Decode(version['channelListBase64'] as String),
      'manifest': version['manifest'] as Object,
    });
    final programmes = await decodeServerEpgProgrammes({
      'bytes': base64Decode(version['programmesBase64'] as String),
      'nowUtc': version['checkedAtUtc'] as int,
      'identities': list.identities,
      'attributions': [for (final c in list.attributions) c.json],
    });
    expect([
      for (final p in programmes.channels[id]!.programmes) p.title,
    ], version['expectedTitles']);
  });

  test('requests name channels by digest and stay short', () async {
    final seen = <Uri>[];
    final http = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    http.listen((request) async {
      seen.add(request.uri);
      request.response.add([1, 2, 3]);
      await request.response.close();
    });
    final client = BobTvApiClient(
      httpClient: HttpClient(),
      baseUri: Uri.parse('http://127.0.0.1:${http.port}'),
      recordDiagnostics: false,
    );
    final ids = [
      for (var i = 0; i < ServerEpgProgrammeLoader.batchSize; i++) '频道 $i,&',
    ];
    expect(await client.downloadEpgProgrammes(ids), [1, 2, 3]);
    client.close();
    await http.close(force: true);
    expect(seen.single.path, '/api/v1/epg/programmes');
    final keys = seen.single.queryParameters['channels']!.split(',');
    expect(keys, hasLength(48));
    expect(keys, everyElement(matches(RegExp(r'^[a-f0-9]{32}$'))));
    expect('${seen.single}'.length, lessThan(2048));
  });
}
