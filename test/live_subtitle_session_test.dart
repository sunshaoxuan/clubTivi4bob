import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:media_kit/media_kit.dart';
import 'package:clubtivi/features/player/live_subtitle_session.dart';
import 'package:clubtivi/features/player/native_subtitle_selection.dart';
import 'package:clubtivi/features/player/client_subtitle_runtime.dart';
import 'package:clubtivi/features/player/subtitle_status.dart';

class _Streams extends Fake implements PlayerStream {
  @override
  Stream<Tracks> get tracks => const Stream.empty();
  @override
  Stream<Duration> get position => const Stream.empty();
  @override
  Stream<bool> get buffering => const Stream.empty();
  @override
  Stream<bool> get playing => const Stream.empty();
}

class _Player extends Fake implements Player {
  @override
  PlatformPlayer? get platform => null;
  @override
  PlayerState state = const PlayerState(
    position: Duration(seconds: 1),
    playing: true,
  );
  @override
  PlayerStream stream = _Streams();
  @override
  Future<void> setSubtitleTrack(SubtitleTrack track) async {}
}

void main() {
  for (final (sourceKind, source) in [
    (
      'protocol-adapter fixture',
      'https://romance-rakuten-tv-uk.fast.rakuten.tv/v1/master/fixture/production-LiveChannel-6076/master.m3u8',
    ),
    (
      'ordinary public HLS fixture',
      'https://media.example.org/public-movie/master.m3u8',
    ),
  ]) {
    for (final mode in ['ready', 'missing_tools', 'missing_context']) {
      test(
        'EPG-bound local source uses resource protocol: $sourceKind $mode',
        () async {
          await ClientSubtitleRuntime.initialize();
          final previous = (
            ClientSubtitleRuntime.asr,
            ClientSubtitleRuntime.remux,
            ClientSubtitleRuntime.model,
          );
          ClientSubtitleRuntime.asr = mode == 'missing_tools' ? null : 'unused';
          ClientSubtitleRuntime.remux = mode == 'missing_tools'
              ? null
              : 'unused';
          ClientSubtitleRuntime.model = mode == 'missing_tools'
              ? null
              : 'unused';
          final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
          final programme = <String, Object?>{
            'key': 'synthetic-programme',
            'title': 'Synthetic Movie',
            'imdbId': 'tt1234567',
            'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 300,
          };
          final paths = <String>[];
          server.listen((request) async {
            paths.add(request.uri.path);
            final body =
                jsonDecode(await utf8.decoder.bind(request).join()) as Map;
            if (request.uri.path == '/client/sessions') {
              expect(body['features'], contains('resourceTimelineV1'));
              expect(body['programme'], programme);
            }
            request.response
              ..headers.contentType = ContentType.json
              ..write(
                jsonEncode({
                  'session': '1' * 32,
                  'source': source,
                  'programme': programme,
                  'programmeKey': programme['key'],
                  'resourceTimelineV1': true,
                  'windows': [],
                  'resourceManifest': {'state': 'pending', 'resources': []},
                }),
              );
            await request.response.close();
          });
          final player = _Player();
          final selection = NativeSubtitleSelection(player);
          final session = LiveSubtitleSession(
            player,
            selection,
            serviceEndpoint: 'http://127.0.0.1:${server.port}/',
            programmeLookup: (_) async =>
                mode == 'missing_context' ? null : programme,
          )..segmentAt = (_) => null;
          addTearDown(() async {
            await session.dispose();
            await selection.dispose();
            await server.close(force: true);
            ClientSubtitleRuntime.asr = previous.$1;
            ClientSubtitleRuntime.remux = previous.$2;
            ClientSubtitleRuntime.model = previous.$3;
          });
          expect(await session.prepare(source), source);
          for (var i = 0; i < 50 && paths.isEmpty; i++) {
            await Future<void>.delayed(const Duration(milliseconds: 10));
          }
          expect(
            paths,
            mode == 'missing_tools'
                ? isEmpty
                : contains(mode == 'ready' ? '/client/sessions' : '/sessions'),
          );
          expect(session.text.value, isEmpty);
        },
      );
    }
  }

  for (final source in [
    'https://romance-rakuten-tv-uk.fast.rakuten.tv/v1/master/fixture/production-LiveChannel-6076/master.m3u8',
    'https://media.example.org/public-movie/master.m3u8',
  ]) {
    test(
      'every production source waits for a current EPG (${Uri.parse(source).host})',
      () async {
        await ClientSubtitleRuntime.initialize();
        final previous = (
          ClientSubtitleRuntime.asr,
          ClientSubtitleRuntime.remux,
          ClientSubtitleRuntime.model,
        );
        ClientSubtitleRuntime.asr = ClientSubtitleRuntime.remux =
            ClientSubtitleRuntime.model = null;
        final player = _Player();
        final selection = NativeSubtitleSelection(player);
        var calls = 0;
        final session = LiveSubtitleSession(
          player,
          selection,
          serviceEndpoint: 'https://bobtv.briconbric.com/api/v1/subtitles/',
          programmeLookup: (_) async => null,
          client: MockClient((_) async {
            calls++;
            return http.Response('{}', 404);
          }),
        )..segmentAt = (_) => null;
        addTearDown(() async {
          await session.dispose();
          await selection.dispose();
          ClientSubtitleRuntime.asr = previous.$1;
          ClientSubtitleRuntime.remux = previous.$2;
          ClientSubtitleRuntime.model = previous.$3;
        });
        expect(await session.prepare(source), source);
        expect(session.status.value, SubtitlePhase.programmeUnavailable);
        expect(calls, 0);
        expect(player.state.position, const Duration(seconds: 1));
      },
    );
  }
  test(
    'warming optional media keeps the original provider and no captions',
    () async {
      final player = _Player();
      final selection = NativeSubtitleSelection(player);
      final session = LiveSubtitleSession(
        player,
        selection,
        client: MockClient(
          (_) async => http.Response(
            jsonEncode({
              'session': 'warming',
              'source': 'channel',
              'playbackReady': false,
              'playbackUrl': 'http://127.0.0.1/unready',
              'windows': [],
            }),
            200,
          ),
        ),
        serviceEndpoint: 'http://127.0.0.1/',
      );
      expect(await session.prepare('channel'), 'channel');
      session.activate();
      expect(selection.external, isFalse);
      expect(session.text.value, isEmpty);
      await session.dispose();
      await selection.dispose();
    },
  );
  test('late session response cannot caption the next channel', () async {
    final response = Completer<http.Response>();
    final player = _Player();
    final selection = NativeSubtitleSelection(player);
    final session = LiveSubtitleSession(
      player,
      selection,
      client: MockClient((request) => response.future),
      serviceEndpoint: 'http://127.0.0.1/',
    );
    final preparing = session.prepare('old-channel');
    await Future<void>.delayed(Duration.zero);
    session.clear();
    response.complete(
      http.Response(
        jsonEncode({
          'session': 'old',
          'source': 'old-channel',
          'playbackReady': true,
          'playbackUrl': 'http://127.0.0.1/video',
          'windows': [],
        }),
        200,
      ),
    );
    expect(await preparing, 'old-channel');
    session.activate();
    expect(session.text.value, isEmpty);
    expect(selection.external, isFalse);
    await session.dispose();
    await selection.dispose();
  });
  test('expired service lease hides captions without touching video', () async {
    var requests = 0;
    final player = _Player();
    final selection = NativeSubtitleSelection(player);
    final session = LiveSubtitleSession(
      player,
      selection,
      client: MockClient(
        (request) async => ++requests > 1
            ? http.Response('', 503)
            : http.Response(
                jsonEncode({
                  'session': 'a',
                  'source': 'channel',
                  'playbackReady': true,
                  'playbackUrl': 'http://127.0.0.1/video',
                  'windows': [
                    {
                      'start': 0,
                      'end': 10,
                      'state': 'LOCKED',
                      'program': 'movie',
                      'asset': 'verified',
                      'tracks': [
                        {
                          'language': 'en',
                          'verified': true,
                          'cues': [
                            {'start': 0, 'end': 10, 'text': 'Hello'},
                          ],
                        },
                      ],
                    },
                  ],
                }),
                200,
              ),
      ),
      serviceEndpoint: 'http://127.0.0.1/',
    );
    expect(await session.prepare('channel'), 'http://127.0.0.1/video');
    session.activate();
    expect(session.text.value, 'Hello');
    await Future<void>.delayed(const Duration(seconds: 4));
    expect(session.text.value, isEmpty);
    expect(player.state.position, const Duration(seconds: 1));
    await session.dispose();
    await selection.dispose();
  });
  test(
    'unbound private source never enters production caption discovery',
    () async {
      var calls = 0;
      final player = _Player();
      final selection = NativeSubtitleSelection(player);
      final session = LiveSubtitleSession(
        player,
        selection,
        programmeLookup: (_) async => null,
        serviceEndpoint: 'https://bobtv.briconbric.com/api/v1/subtitles/',
        client: MockClient((_) async {
          calls++;
          return http.Response('', 404);
        }),
      );
      const source = 'https://private.example/live?token=private';
      expect(await session.prepare(source), source);
      expect(calls, 0);
      await session.dispose();
      await selection.dispose();
    },
  );

  test(
    'programme change rejects old captions and buffering hides text without seek',
    () async {
      Map<String, Object?>? programme = {
        'key': 'event-a',
        'movieId': 'film-a',
        'clockIsSubtitleOffset': false,
      };
      var replyKey = 'event-a';
      var rejectNextUpdate = false;
      final requests = <http.Request>[];
      final player = _Player();
      final selection = NativeSubtitleSelection(player);
      Map<String, Object?> reply() => {
        'session': 'session',
        'source': 'channel',
        'programmeKey': replyKey,
        'playbackReady': true,
        'playbackUrl': 'http://127.0.0.1/media',
        'windows': [
          {
            'start': 0,
            'end': 10,
            'state': 'LOCKED',
            'program': 'confirmed',
            'asset': 'asset',
            'tracks': [
              {
                'language': 'en',
                'verified': true,
                'cues': [
                  {'start': 0, 'end': 10, 'text': replyKey},
                ],
              },
            ],
          },
        ],
      };
      final session = LiveSubtitleSession(
        player,
        selection,
        programmeLookup: (_) async => programme,
        serviceEndpoint: 'http://127.0.0.1/',
        client: MockClient((request) async {
          requests.add(request);
          if (request.url.path.endsWith('/programme') && rejectNextUpdate) {
            rejectNextUpdate = false;
            return http.Response('', 503);
          }
          return http.Response(jsonEncode(reply()), 200);
        }),
      );
      await session.prepare('channel');
      session.activate();
      expect(session.text.value, 'event-a');
      expect(
        (jsonDecode(requests.first.body) as Map)['programme']['movieId'],
        'film-a',
      );
      player.state = const PlayerState(
        position: Duration(seconds: 1),
        playing: true,
        buffering: true,
      );
      session.activate();
      expect(session.text.value, isEmpty);
      player.state = const PlayerState(
        position: Duration(seconds: 1),
        playing: true,
      );
      session.activate();
      expect(session.text.value, 'event-a');
      programme = {
        'key': 'event-b',
        'movieId': 'film-b',
        'clockIsSubtitleOffset': false,
      };
      await session.refreshProgramme();
      expect(session.text.value, isEmpty);
      expect(
        requests.where((r) => r.url.path.endsWith('/programme')).length,
        1,
      );
      replyKey = 'event-b';
      rejectNextUpdate = true;
      await session.refreshProgramme();
      expect(session.text.value, isEmpty);
      await session.refreshProgramme();
      expect(
        requests.where((r) => r.url.path.endsWith('/programme')).length,
        3,
      );
      expect(session.text.value, 'event-b');
      expect(player.state.position, const Duration(seconds: 1));
      programme = null;
      await session.refreshProgramme();
      expect(session.text.value, 'event-b');
      await session.dispose();
      await selection.dispose();
    },
  );
}
