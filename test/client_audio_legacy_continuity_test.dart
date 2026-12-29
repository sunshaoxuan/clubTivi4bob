import 'dart:convert';
import 'local_subtitle_alignment_test.dart' as data;
import 'package:clubtivi/features/player/local_subtitle_resources.dart';
import 'dart:io';
import 'dart:typed_data';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:media_kit/media_kit.dart';
import 'package:media_kit/src/player/native/player/real.dart' as native;
import 'package:clubtivi/features/player/client_audio_subtitles.dart';
import 'package:clubtivi/features/player/client_subtitle_runtime.dart';
import 'package:clubtivi/features/player/hls_buffer_proxy.dart';
import 'package:clubtivi/features/player/subtitle_preferences.dart';
import 'package:clubtivi/features/player/subtitle_variants.dart';
import 'package:clubtivi/features/player/subtitle_status.dart';
import 'package:clubtivi/core/i18n/app_language.dart';

class _Native extends Fake implements native.NativePlayer {
  _Native(this.owner);
  final _Player owner;
  var sequence = 0;
  bool hold = false;
  String filter = '';
  @override
  Future<void> command(
    List<String> args, {
    bool waitForInitialization = true,
  }) async {
    if (args.length >= 3 && args[0] == 'af' && args[1] == 'add') {
      filter = args[2];
    }
  }

  @override
  Future<String> getProperty(
    String name, {
    bool waitForInitialization = true,
  }) async {
    if (name == 'af') return filter;
    if (hold || !name.startsWith('af-metadata/')) return '';
    final start = sequence * 2.0;
    sequence++;
    owner.state = PlayerState(
      position: Duration(milliseconds: ((start + 2) * 1000).round()),
      playing: true,
    );
    final samples = Int16List.fromList(
      List.generate(2 * 16000, (i) => i.isEven ? 4000 : -4000),
    );
    return jsonEncode({
      'lavfi.bobtv_pcm.sequence': sequence,
      'lavfi.bobtv_pcm.start': start,
      'lavfi.bobtv_pcm.end': start + 2,
      'lavfi.bobtv_pcm.epoch': 1,
      'lavfi.bobtv_pcm.pcm': base64Encode(samples.buffer.asUint8List()),
    });
  }
}

class _Player extends Fake implements Player {
  _Player() {
    backend = _Native(this);
  }
  late final _Native backend;
  @override
  PlayerState state = const PlayerState(playing: true);
  @override
  PlatformPlayer get platform => backend;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final mode in ['bound', 'wrong key', 'wrong asset', 'empty']) {
    test('never consume a server-timed window: $mode', () async {
      SubtitlePreferences.instance.initialize(null);
      SubtitlePreferences.instance.choose(AppLanguage.japanese);
      final player = _Player();
      player.state = PlayerState(
        position: const Duration(seconds: 5),
        playing: true,
      );
      final context = <String, Object?>{
        'key': 'player-epg:${'a' * 64}',
        'contextKind': 'player-epg-v1',
        'startUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 - 60,
        'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 600,
        'catalogChannelId': 'fixture',
        'title': 'Fixture',
        'movieId': null,
      };
      const source = 'https://public.example/movie.m3u8';
      final session = ClientAudioSubtitles(
        player,
        Uri.parse('http://127.0.0.1/'),
        (_) => HlsPlaybackSegment(
          sequence: 1,
          start: 0,
          end: 100,
          asset: 'actual',
          movieId: null,
          ad: false,
        ),
        onChanged: () {},
        programmeLookup: (_) async => context,
        variantOptions: ValueNotifier(const SubtitleVariantOptions()),
        client: MockClient(
          (_) async => http.Response(
            jsonEncode({
              'session': 'a' * 32,
              'source': source,
              'programme': context,
              'programmeKey': mode == 'wrong key' ? 'stale' : context['key'],
              'subtitleStatus': {
                'phase': 'LOCKED',
                'candidateCount': 0,
                'availableLanguages': ['en'],
              },
              'windows': [
                {
                  'start': 0,
                  'end': 10,
                  'state': 'LOCKED',
                  'program': null,
                  'asset': mode == 'wrong asset' ? 'other' : 'actual',
                  'tracks': [
                    {
                      'language': 'en',
                      'verified': true,
                      'cues': mode == 'empty'
                          ? []
                          : [
                              {
                                'start': 3,
                                'end': 8,
                                'text': 'a verified test sentence',
                              },
                            ],
                    },
                  ],
                },
              ],
            }),
            200,
          ),
        ),
      );
      try {
        await session.start(source, context);
        session.activate();
        expect(session.text, isEmpty);
        expect(session.phase, SubtitlePhase.unavailable);
        expect(session.recognitionStarted, isFalse);
      } finally {
        await session.dispose();
      }
    });
  }
  for (final acknowledged in [true, false, null]) {
    final local = acknowledged == null;
    test(
      local
          ? 'two local anchors render English with no timing requests'
          : 'no capture or observations when a server offers only legacy timing ($acknowledged)',
      () async {
        final root = await Directory.systemTemp.createTemp(
          'bobtv-synthetic-asr-',
        );
        final script = File('${root.path}/worker.py');
        await script.writeAsString("""import sys,json
print(json.dumps({'ready':True,'model':'synthetic'}),flush=True)
for line in sys.stdin:
 import os
 if os.path.exists(__file__+'.stop'):
  open(__file__+'.exited','w').close()
  sys.exit(6)
 r=json.loads(line)
 words=[{'word':w,'start':i*.3,'end':i*.3+.2,'probability':.99} for i,w in enumerate(['This','is','our','first','sentence','We','should','go','back','home'])]
 print(json.dumps({'id':r.get('id'),'words':words,'audioLanguage':'en','processSeconds':.001}),flush=True)
""");
        final prior = (
          ClientSubtitleRuntime.asr,
          ClientSubtitleRuntime.remux,
          ClientSubtitleRuntime.model,
          ClientSubtitleRuntime.systemAsr,
        );
        ClientSubtitleRuntime.asr =
            Platform.environment['BOBTV_SYNC_E2E_PYTHON'] ??
            (Platform.isWindows ? 'python' : 'python3');
        ClientSubtitleRuntime.model = script.path;
        ClientSubtitleRuntime.remux = 'unused';
        ClientSubtitleRuntime.systemAsr = null;
        SubtitlePreferences.instance.initialize(null);
        SubtitlePreferences.instance.choose(AppLanguage.english);
        final player = _Player();
        final file = data.fixture(
          programme: 'synthetic-programme',
          edit: (body) {
            final cues = (body['tracks'] as List).first['cues'] as List;
            cues[0]['end'] = 1201.4;
            cues[1]['start'] = 1201.5;
            cues[1]['end'] = 1219.0;
          },
        );
        var posts = 0, observations = 0, downloads = 0;
        final requests = <http.Request>[];
        const windowEnd = 18.0;
        Map<String, Object?> response() => {
          'session': 'a' * 32,
          'source': 'https://public.example/movie.m3u8',
          'programmeKey': 'synthetic-programme',
          'programme': {
            'key': 'synthetic-programme',
            'movieId': 'synthetic-film',
            'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 600,
          },
          'transportClockVerified': acknowledged,
          'resourceTimelineV1': local,
          if (local)
            'resourceManifest': {
              'programmeKey': 'synthetic-programme',
              'state': 'available',
              'resources': [
                {
                  'id': file.descriptor.id,
                  'version': file.descriptor.version,
                  'referenceVersion': file.descriptor.referenceVersion,
                  'sourceLanguage': 'en',
                  'bytes': file.raw.length,
                  'variantIds': [data.variant],
                  'identityVerified': true,
                  'deliveryAllowed': true,
                },
              ],
            },
          'audioLanguageV1': true,
          'subtitleStatus': {
            'phase': 'LOCKED',
            'candidateCount': 1,
            'availableLanguages': ['en'],
          },
          'windows': [
            {
              'start': 0.0,
              'end': windowEnd,
              'state': 'LOCKED',
              'program': 'synthetic-film',
              'asset': 'synthetic-asset',
              'tracks': [
                {
                  'language': 'en',
                  'verified': true,
                  'cues': [
                    {
                      'start': 4.0,
                      'end': windowEnd,
                      'text': 'we should leave right now',
                    },
                  ],
                },
              ],
            },
          ],
        };
        final client = MockClient((request) async {
          requests.add(request);
          if (request.url.path.contains('/resources/')) {
            downloads++;
            return http.Response.bytes(file.raw, 200);
          }
          if (request.url.path.endsWith('/observations')) {
            observations++;
          } else if (request.method == 'POST') {
            posts++;
            expect(
              jsonDecode(request.body)['features'],
              contains('localAlignmentOnlyV1'),
            );
          }
          return http.Response(jsonEncode(response()), 200);
        });
        final session = ClientAudioSubtitles(
          player,
          Uri.parse('http://127.0.0.1/'),
          (_) => HlsPlaybackSegment(
            sequence: 1,
            start: 0,
            end: 10000,
            asset: 'synthetic-asset',
            movieId: 'synthetic-film',
            ad: false,
          ),
          onChanged: () {},
          client: client,
          resourceCache: LocalSubtitleResourceCache(
            directory: () async => root,
          ),
          variantOptions: ValueNotifier(const SubtitleVariantOptions()),
        );
        try {
          await session.start('https://public.example/movie.m3u8', null);
          session.activate();
          if (local) {
            final limit = DateTime.now().add(const Duration(seconds: 10));
            while (session.text.isEmpty && DateTime.now().isBefore(limit)) {
              await Future<void>.delayed(const Duration(milliseconds: 40));
            }
            expect(downloads, 1);
            expect(
              session.text,
              data.phrases[1],
              reason:
                  'phase=${session.phase}, packets=${player.backend.sequence}',
            );
            expect(session.phase, SubtitlePhase.ready);
            // Fail the next recognition, not the decoder or playback clock.
            await File('${script.path}.stop').create();
            final exited = File('${script.path}.exited');
            while (!await exited.exists() && DateTime.now().isBefore(limit)) {
              await Future<void>.delayed(const Duration(milliseconds: 10));
            }
            player.backend.hold = true;
            expect(await exited.exists(), isTrue);
            await Future<void>.delayed(const Duration(milliseconds: 300));
            player.state = PlayerState(
              position: const Duration(seconds: 8),
              playing: true,
            );
            session.render();
            expect(
              session.text,
              data.phrases[1],
              reason: 'worker restart must preserve current clock',
            );
            expect(session.phase, SubtitlePhase.ready);
            session.clockUnavailable();
            session.render();
            expect(session.text, isEmpty);
            expect(session.phase, SubtitlePhase.clockUnavailable);
          } else {
            await Future<void>.delayed(const Duration(milliseconds: 400));
          }
          for (final request in requests) {
            expect(
              request.url.queryParameters.containsKey('position'),
              isFalse,
            );
            expect(
              request.body,
              isNot(matches(r'"(words|position|pcm|epoch|sourceClock)"')),
            );
          }
          expect(posts, 1);
          expect(observations, 0);
          if (local) return;
          expect(player.backend.sequence, 0);
          expect(session.recognitionStarted, isFalse);
          expect(session.text, isEmpty);
          expect(session.phase, SubtitlePhase.resourceUnavailable);
        } finally {
          await session.dispose();
          await root.delete(recursive: true);
          ClientSubtitleRuntime.asr = prior.$1;
          ClientSubtitleRuntime.remux = prior.$2;
          ClientSubtitleRuntime.model = prior.$3;
          ClientSubtitleRuntime.systemAsr = prior.$4;
        }
      },
    );
  }
}
