// Controlled loopback acceptance, never a real-film alignment measurement.
// Requires an existing local WAV fixture; generates no speech or music.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:media_kit/media_kit.dart';
import 'package:window_manager/window_manager.dart';
import 'package:clubtivi/core/app_diagnostics.dart';
import 'package:clubtivi/core/i18n/app_language.dart';
import 'package:clubtivi/features/player/client_audio_subtitles.dart';
import 'package:clubtivi/features/player/client_subtitle_runtime.dart';
import 'package:clubtivi/features/player/hls_buffer_proxy.dart';
import 'package:clubtivi/features/player/subtitle_preferences.dart';
import 'package:clubtivi/features/player/subtitle_variants.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  MediaKit.ensureInitialized();
  await windowManager.ensureInitialized();
  final out = Directory(Platform.environment['BOBTV_LOOPBACK_OUTPUT']!);
  final media = File(Platform.environment['BOBTV_LOOPBACK_WAV']!);
  await out.create(recursive: true);
  if (!await media.exists()) throw StateError('Existing local WAV required');
  await AppDiagnostics.instance.initialize(
    directoryOverride: Directory('${out.path}/logs'),
  );
  SubtitlePreferences.instance.initialize(null);
  SubtitlePreferences.instance.choose(AppLanguage.english);
  await ClientSubtitleRuntime.initialize();
  // This fixture exercises packaged Whisper without a system speech prompt.
  ClientSubtitleRuntime.systemAsr = null;
  final player = Player();
  await player.setVolume(0);
  final display = ValueNotifier('Controlled loopback subtitle QA');
  runApp(
    Directionality(
      textDirection: TextDirection.ltr,
      child: ColoredBox(
        color: const Color(0xFF101010),
        child: Center(
          child: ValueListenableBuilder<String>(
            valueListenable: display,
            builder: (_, value, child) => Text(
              value,
              textAlign: TextAlign.center,
              style: const TextStyle(color: Color(0xFFFFFFFF), fontSize: 20),
            ),
          ),
        ),
      ),
    ),
  );
  await windowManager.setTitle('BobTV loopback subtitle QA');
  await windowManager.setSize(const Size(720, 400));
  await windowManager.show();

  final watch = Stopwatch()..start();
  final events = <Map<String, dynamic>>[];
  var resources = false, switched = false, localLock = false;
  var asrBeforeResources = 0, ready = 0, windows = 0, dialogue = 0;
  var dialogueAfterLock = 0, dialogueAfterSwitch = 0;
  List<Map<String, dynamic>> cues = [];
  final variant = List.filled(64, 'a').join();
  final sessionIds = <String, String>{};
  final eventStream = AppDiagnostics.instance.recordedEvents.listen((raw) {
    // recordedEvents emits event names; full fields remain in the local log.
    final row = <String, dynamic>{'event': raw};
    events.add(row);
    if (row['event'] == 'client_asr_ready') {
      ready++;
      if (!resources || switched) asrBeforeResources++;
    }
    if (row['event'] == 'client_asr_window') windows++;
    if (row['event'] == 'client_local_subtitle_alignment') localLock = true;
  });
  final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
  late final String source;
  final base = Uri.parse('http://127.0.0.1:${server.port}/');
  source = media.uri.toString();
  final programmeA = <String, Object?>{
    'key': 'loopback-a',
    'movieId': 'loopback-a',
    'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 600,
  };
  final programmeB = {
    ...programmeA,
    'key': 'loopback-b',
    'movieId': 'loopback-b',
  };
  final httpSubscription = server.listen((request) async {
    try {
      if (request.connectionInfo?.remoteAddress.isLoopback != true) {
        request.response.statusCode = 403;
        await request.response.close();
        return;
      }
      var token = request.uri.path.split('/').where((p) => p.isNotEmpty).last;
      Map? body;
      if (request.method == 'POST') {
        body = jsonDecode(await utf8.decoder.bind(request).join()) as Map;
        if (request.uri.path == '/sessions') {
          token = sessionIds.isEmpty ? 'first' : 'second';
          sessionIds[token] = (body['programme'] as Map)['key'] as String;
        } else if (request.uri.path.endsWith('/observations')) {
          token = request.uri.path.split('/')[2];
          final words = body['words'] as List;
          if (words.isNotEmpty) {
            dialogue++;
            if (localLock) dialogueAfterLock++;
            if (switched) dialogueAfterSwitch++;
            // Intentional protocol fixture, not independently found subtitles.
            // Echo one received four-word anchor so uniqueness is deterministic.
            if (cues.isEmpty && words.length >= 4) {
              // The tail remains in the next overlapping recognition window.
              // An onset already outside it cannot test the local lock path.
              final anchor = words.skip(words.length - 4).toList();
              final first = anchor.first as Map;
              final at = (body['start'] as num) + (first['start'] as num);
              cues = [
                {
                  'index': 1,
                  'start': at + .5,
                  'end': 180.0,
                  'text': anchor.map((w) => (w as Map)['word']).join(' '),
                },
              ];
              await File('${out.path}/fixture-anchor.json').writeAsString(
                jsonEncode({
                  'start': body['start'],
                  'words': words,
                  'cue': cues.first,
                }),
              );
            }
          }
        }
      }
      final isFirst = sessionIds[token] == 'loopback-a';
      final hasResources = isFirst && resources;
      final hasTimeline = isFirst && cues.isNotEmpty;
      final response = {
        'session': token,
        'source': source,
        'clientClock': true,
        'audioLanguageV1': true,
        'transportClockVerified': false,
        'programmeKey': isFirst ? 'loopback-a' : 'loopback-b',
        'programme': isFirst ? programmeA : programmeB,
        'subtitleStatus': {
          'phase': hasResources ? 'synchronizing' : 'searching',
          'candidateCount': hasResources ? 1 : 0,
          'sourceLanguages': hasResources ? ['it'] : <String>[],
          'variantCandidates': hasTimeline
              ? [
                  {
                    'id': variant,
                    'language': 'en',
                    'provider': 'loopback fixture',
                    'label':
                        'injected fixture anchor, not a real subtitle resource',
                  },
                ]
              : <Object>[],
          'availableLanguages': hasTimeline ? ['en'] : <String>[],
          'selectedVariantId': null,
          'activeVariantId': hasTimeline ? variant : null,
        },
        'windows': hasTimeline
            ? [
                {
                  'start': 0.0,
                  'end': 180.0,
                  'state': 'LOCKED',
                  'program': 'loopback-a',
                  'asset': 'loopback-a',
                  'tracks': [
                    {
                      'language': 'en',
                      'variantId': variant,
                      'verified': true,
                      'cues': cues,
                    },
                  ],
                },
              ]
            : <Object>[],
      };
      request.response.headers.contentType = ContentType.json;
      request.response.write(jsonEncode(response));
      await request.response.close();
    } catch (_) {
      request.response.statusCode = 500;
      await request.response.close();
    }
  });
  final options = ValueNotifier(const SubtitleVariantOptions());
  ClientAudioSubtitles create(Map<String, Object?> programme) =>
      ClientAudioSubtitles(
        player,
        base,
        (_) => HlsPlaybackSegment(
          sequence: 1,
          start: 0,
          end: 180,
          asset: programme['key'] as String,
          movieId: programme['movieId'] as String,
          ad: false,
        ),
        variantOptions: options,
        onChanged: () {},
      );
  var client = create(programmeA);
  var passed = false;
  var sawSourceOnly = false, sawCaption = false, switchCleared = false;
  int? lockAt;
  final errors = <String>[];
  final errorSubscription = player.stream.error.listen(errors.add);
  try {
    await player.open(Media(media.path));
    await client.start(source, programmeA);
    client.activate();
    while (watch.elapsed.inSeconds < 95) {
      await Future<void>.delayed(const Duration(milliseconds: 100));
      if (watch.elapsed.inSeconds >= 5) resources = true;
      sawSourceOnly |=
          options.value.resourceCount > 0 && options.value.candidates.isEmpty;
      sawCaption |= client.text.isNotEmpty;
      display.value =
          '${client.phase.name}\n${client.text}\n'
          'resources=${options.value.resourceCount}, display=${options.value.candidates.length}\n'
          'ASR windows=$windows, loopback dialogue=$dialogue';
      if (localLock && lockAt == null) lockAt = watch.elapsedMilliseconds;
      if (lockAt != null && watch.elapsedMilliseconds - lockAt > 18000) {
        await client.dispose();
        switched = true;
        options.value = const SubtitleVariantOptions();
        final oldReady = ready;
        client = create(programmeB);
        await client.start(source, programmeB);
        client.activate();
        await Future<void>.delayed(const Duration(seconds: 6));
        switchCleared =
            client.text.isEmpty &&
            options.value.resourceCount == 0 &&
            ready == oldReady;
        passed =
            asrBeforeResources == 0 &&
            ready > 0 &&
            windows >= 2 &&
            sawSourceOnly &&
            sawCaption &&
            localLock &&
            switchCleared &&
            dialogueAfterLock == 0 &&
            dialogueAfterSwitch == 0 &&
            errors.isEmpty;
        break;
      }
    }
  } finally {
    await client.dispose();
    await player.dispose();
    await eventStream.cancel();
    await errorSubscription.cancel();
    await server.close(force: true);
    await httpSubscription.cancel();
    await AppDiagnostics.instance.flush();
    await File('${out.path}/result.json').writeAsString(
      jsonEncode({
        'scope':
            'controlled loopback; real decoded local fixture and packaged Whisper; injected timeline; not real-film acceptance',
        'passed': passed,
        'elapsedMs': watch.elapsedMilliseconds,
        'asrBeforeResources': asrBeforeResources,
        'asrReady': ready,
        'asrWindows': windows,
        'sourceOnlyObserved': sawSourceOnly,
        'injectedCaptionRenderedByClient': sawCaption,
        'localLock': localLock,
        'lockAtMs': lockAt,
        'dialogueObservations': dialogue,
        'dialogueAfterLock': dialogueAfterLock,
        'dialogueAfterSwitch': dialogueAfterSwitch,
        'switchCleared': switchCleared,
        'errors': errors,
        'mute': 'BobTV player volume=0; system mixer untouched',
      }),
    );
    await File('${out.path}/events.json').writeAsString(jsonEncode(events));
  }
  exit(passed ? 0 : 1);
}
