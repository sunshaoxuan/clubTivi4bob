import 'dart:convert';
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
    if (!name.startsWith('af-metadata/')) return '';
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
    test('verified English generic EPG window: $mode', () async {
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
        expect(session.text, mode == 'bound' ? 'a verified test sentence' : '');
        expect(session.phase == SubtitlePhase.englishFallback, mode == 'bound');
      } finally {
        await session.dispose();
      }
    });
  }
  for (final requiredSpeech in [1, 3]) {
    test(
      'bounded legacy windows keep bootstrap until transport proof ($requiredSpeech)',
      () async {
        final root = await Directory.systemTemp.createTemp(
          'bobtv-synthetic-asr-',
        );
        final script = File('${root.path}/worker.py');
        await script.writeAsString("""import sys,json
print(json.dumps({'ready':True,'model':'synthetic'}),flush=True)
for line in sys.stdin:
 r=json.loads(line)
 words=[{'word':w,'start':i*.3,'end':i*.3+.2,'probability':.99} for i,w in enumerate(['we','should','leave','right','now'])]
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
        double? firstWindowDuration;
        var speech = 0, clocks = 0;
        var acknowledged = false;
        double windowEnd = 18;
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
          'resourceTimelineV1': false,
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
          if (request.method == 'POST' &&
              request.url.path.endsWith('/observations')) {
            final body = jsonDecode(request.body) as Map;
            if ((body['words'] as List).isNotEmpty) {
              firstWindowDuration ??=
                  (body['end'] as num).toDouble() -
                  (body['start'] as num).toDouble();
              speech++;
              windowEnd = (body['end'] as num).toDouble() + 30;
              if (speech >= requiredSpeech) acknowledged = true;
            } else {
              clocks++;
              if (acknowledged) {
                windowEnd = (body['position'] as num).toDouble() + 30;
              }
            }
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
          variantOptions: ValueNotifier(const SubtitleVariantOptions()),
        );
        try {
          await session.start('https://public.example/movie.m3u8', null);
          session.activate();
          final deadline = DateTime.now().add(const Duration(seconds: 8));
          while (!acknowledged && DateTime.now().isBefore(deadline)) {
            await Future<void>.delayed(const Duration(milliseconds: 50));
          }
          expect(
            speech,
            requiredSpeech,
            reason:
                'a local anchor cannot replace server transport proof for a bounded timeline',
          );
          expect(firstWindowDuration, lessThanOrEqualTo(4.0));
          final atAck = player.backend.sequence;
          while (player.backend.sequence < atAck + 16) {
            await Future<void>.delayed(const Duration(milliseconds: 50));
          }
          expect(
            speech,
            requiredSpeech,
            reason: 'once transport is verified, further speech stays local',
          );
          // A later lost transport proof must resume bootstrap, even when the
          // current local offset remains useful for the cached window.
          acknowledged = false;
          final recoveryDeadline = DateTime.now().add(
            const Duration(seconds: 4),
          );
          while (!acknowledged && DateTime.now().isBefore(recoveryDeadline)) {
            await Future<void>.delayed(const Duration(milliseconds: 50));
          }
          expect(speech, requiredSpeech + 1);
          final afterRecovery = player.backend.sequence;
          while (player.backend.sequence < afterRecovery + 8) {
            await Future<void>.delayed(const Duration(milliseconds: 50));
          }
          expect(speech, requiredSpeech + 1);
          expect(clocks, greaterThan(0));
          expect(player.state.position.inSeconds, greaterThan(18));
          expect(
            session.text,
            isNotEmpty,
            reason: 'captions continue beyond the original bounded window',
          );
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
