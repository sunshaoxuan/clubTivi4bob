import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:media_kit/media_kit.dart';
import 'package:clubtivi/features/player/client_audio_subtitles.dart';
import 'package:clubtivi/features/player/client_subtitle_runtime.dart';
import 'package:clubtivi/features/player/local_subtitle_resources.dart';
import 'package:clubtivi/features/player/subtitle_variants.dart';
import 'package:clubtivi/features/player/subtitle_status.dart';
import 'local_subtitle_alignment_test.dart' as data;

class _Player extends Fake implements Player {
  @override
  PlatformPlayer? get platform => null;
  @override
  PlayerState get state => const PlayerState();
}

// Filesystem completion is asynchronous and CI load can exceed a fixed50ms
// sleep. Wait for the actual protocol event with a strict fixture deadline.
Future<void> _awaitFixture(bool Function() complete) async {
  final deadline = Stopwatch()..start();
  while (!complete()) {
    if (deadline.elapsed > const Duration(seconds: 3)) {
      throw TestFailure('Subtitle fixture did not complete within3seconds');
    }
    await Future<void>.delayed(const Duration(milliseconds: 5));
  }
}

void main() {
  test('original SRT: pin bytes and restrict media IDs, never accept URLs', () {
    final bytes = Uint8List.fromList(
      utf8.encode(
        List.generate(
          3,
          (i) =>
              '${i + 1}\r\n00:00:0$i,000 --> 00:00:0$i,900\r\n<i>Hello &amp; thanks &#233;&#x2019;&apos;&nbsp;OK &amp;lt;</i>',
        ).join('\r\n\r\n'),
      ),
    );
    final row = <String, dynamic>{
      'identityVerified': true,
      'deliveryAllowed': false,
      'sourceLanguage': 'en',
      'variantIds': [data.variant],
      'id': data.id,
      'version': sha256.convert(bytes).toString(),
      'referenceVersion': data.reference,
      'originalSrt': {'fileId': '123', 'imdbId': 'tt1416801', 'cueCount': 3},
    };
    final d = SubtitleResourceDescriptor.parse(row);
    final resource = DownloadedSubtitleResource.decode(bytes, d, 'key');
    expect(
      resource.reference.cues.last.text,
      "Hello & thanks é’'\u00a0OK &lt;",
    );
    expect(resource.reference.cues.last.start, 2);
    expect(
      () => DownloadedSubtitleResource.decode(
        Uint8List.fromList([...bytes, 0]),
        d,
        'key',
      ),
      throwsFormatException,
    );
    for (final id in [
      '0',
      '1?x=1',
      '/',
      'https://example.org',
      '123\n',
      '../1',
    ]) {
      row['originalSrt']['fileId'] = id;
      expect(
        () => SubtitleResourceDescriptor.parse(row),
        throwsFormatException,
      );
    }
  });

  for (final mode in [
    'busy_valid',
    'http503',
    'persistent503',
    'timeout',
    'offline',
    'permanent404',
    'forbidden',
    'busy_forever',
    'dispose',
    'withdrawal',
    'denied',
    'unknown',
    'invalid_body',
    'secondary_busy',
    'mixed_invalid_busy',
    'mixed_unknown_busy',
  ]) {
    test('resource admission backoff: $mode', () async {
      final directory = await Directory.systemTemp.createTemp(
        'subtitle-admission-',
      );
      final variants = ValueNotifier(const SubtitleVariantOptions());
      final f = data.fixture();
      var gets = 0, observations = 0, metadata = 0, secondaryGets = 0;
      var terminalGets = 0;
      final mixed = mode.startsWith('mixed_');
      var everReady = false, droppedAfterReady = false;
      Map<String, Object?> payload({bool absent = false}) => {
        'session': '1' * 32,
        'source': 'https://media.example.org/movie.m3u8',
        'programmeKey': 'programme',
        'programme': {
          'key': 'programme',
          'imdbId': 'tt1416801',
          'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 300,
        },
        'resourceTimelineV1': true,
        'windows': [],
        'subtitleStatus': {
          'phase': 'synchronizing',
          'candidateCount': 1,
          'resourceLanguages': ['en'],
          'variantCandidates': [],
        },
        'resourceManifest': {
          'programmeKey': 'programme',
          'state': absent ? 'unavailable' : 'available',
          'resources': absent
              ? []
              : [
                  {
                    'id': f.descriptor.id,
                    'version': f.descriptor.version,
                    'referenceVersion': f.descriptor.referenceVersion,
                    'sourceLanguage': 'en',
                    'bytes': f.raw.length,
                    'variantIds': [data.variant],
                    'identityVerified': true,
                    'deliveryAllowed': true,
                  },
                  if (mode == 'secondary_busy' || mixed)
                    {
                      'id': 'd' * 64,
                      'version': 'e' * 64,
                      'referenceVersion': f.descriptor.referenceVersion,
                      'sourceLanguage': 'en',
                      'bytes': f.raw.length,
                      'variantIds': [data.variant],
                      'identityVerified': true,
                      'deliveryAllowed': true,
                    },
                ],
        },
      };
      final client = MockClient((request) async {
        if (request.url.path.contains('/resources/')) {
          gets++;
          if (mode == 'persistent503') return http.Response('', 503);
          if (mode == 'permanent404') return http.Response('', 404);
          if (mode == 'forbidden') return http.Response('', 403);
          if (['timeout', 'offline', 'http503'].contains(mode)) {
            if (gets > 1) return http.Response.bytes(f.raw, 200);
            if (mode == 'timeout') throw TimeoutException('temporary');
            if (mode == 'offline') throw const SocketException('temporary');
            return http.Response('', 503);
          }
          if (mixed) {
            if (!request.url.path.contains('/${'d' * 64}/')) {
              terminalGets++;
              return mode == 'mixed_invalid_busy'
                  ? http.Response.bytes(List.filled(f.raw.length, 0), 200)
                  : http.Response(jsonEncode({'error': 'unrecognized'}), 429);
            }
            secondaryGets++;
            return http.Response(
              jsonEncode({'error': 'subtitle_download_limit'}),
              429,
              headers: {'retry-after': '1'},
            );
          }
          if (mode == 'secondary_busy') {
            if (!request.url.path.contains('/${'d' * 64}/')) {
              return http.Response.bytes(f.raw, 200);
            }
            secondaryGets++;
            if (secondaryGets >= 3) return http.Response('', 404);
            return http.Response(
              jsonEncode({'error': 'subtitle_download_limit'}),
              429,
              headers: {'retry-after': '1'},
            );
          }
          if (mode == 'denied' && gets > 1) return http.Response('', 403);
          if (gets == 1 || mode == 'busy_forever') {
            return http.Response(
              mode == 'invalid_body'
                  ? '<not-json>'
                  : jsonEncode({
                      'error': mode == 'unknown'
                          ? 'unrecognized'
                          : 'subtitle_download_limit',
                    }),
              429,
              headers: {'retry-after': '1'},
            );
          }
          return http.Response.bytes(f.raw, 200);
        }
        if (request.url.path.endsWith('/observations')) observations++;
        final isMetadata = request.method == 'GET';
        if (isMetadata) metadata++;
        return http.Response(
          jsonEncode(payload(absent: mode == 'withdrawal' && isMetadata)),
          200,
        );
      });
      late ClientAudioSubtitles audio;
      audio = ClientAudioSubtitles(
        _Player(),
        Uri.parse('https://bobtv.briconbric.com/api/v1/subtitles/client/'),
        (_) => null,
        discoveryOnly: [
          'http503',
          'persistent503',
          'permanent404',
          'forbidden',
        ].contains(mode),
        client: client,
        resourceCache: LocalSubtitleResourceCache(
          directory: () async => directory,
        ),
        variantOptions: variants,
        onChanged: () {
          final ready = audio.hasDownloadedSubtitleResources;
          if (everReady && !ready) droppedAfterReady = true;
          everReady = everReady || ready;
        },
      );
      var disposed = false;
      addTearDown(() async {
        if (!disposed) await audio.dispose();
        variants.dispose();
        await directory.delete(recursive: true);
      });
      final checkStatus = [
        'http503',
        'persistent503',
        'permanent404',
        'forbidden',
      ].contains(mode);
      if (!checkStatus) audio.clockUnavailable();
      await audio.start('https://media.example.org/movie.m3u8', null);
      await _awaitFixture(
        () => gets >= (mode == 'secondary_busy' || mixed ? 2 : 1),
      );
      expect(gets, mode == 'secondary_busy' || mixed ? 2 : 1);
      expect(audio.hasDownloadedSubtitleResources, mode == 'secondary_busy');
      final transient = ['timeout', 'offline', 'http503'].contains(mode);
      if (checkStatus) {
        final phase = switch (mode) {
          'forbidden' => SubtitlePhase.downloadDenied,
          'permanent404' => SubtitlePhase.resourceMissing,
          _ => SubtitlePhase.downloadRetry,
        };
        await _awaitFixture(() => audio.phase == phase);
        expect(audio.phase.message, isNotEmpty);
      }
      if (mode == 'dispose') {
        await audio.dispose();
        disposed = true;
      }
      await Future<void>.delayed(
        Duration(
          milliseconds:
              mode == 'busy_forever' || mode == 'persistent503' || mixed
              ? 5700
              : mode == 'denied' || mode == 'secondary_busy'
              ? 3500
              : 1250,
        ),
      );
      expect(
        gets,
        mode == 'secondary_busy' || mixed
            ? 4
            : transient || mode == 'busy_valid' || mode == 'denied'
            ? 2
            : mode == 'busy_forever' || mode == 'persistent503'
            ? 3
            : 1,
      );
      expect(
        audio.hasDownloadedSubtitleResources,
        transient || mode == 'busy_valid' || mode == 'secondary_busy',
      );
      if (mode == 'persistent503') {
        expect(audio.phase, SubtitlePhase.downloadFailed);
      }
      if (mode == 'secondary_busy') expect(droppedAfterReady, false);
      if (mixed) {
        expect(terminalGets, 1, reason: 'A terminal file is never retried');
        expect(secondaryGets, 3, reason: 'Only the deferred file is retried');
      }
      expect(observations, 0);
      if (transient || mode == 'busy_valid' || mode == 'withdrawal') {
        expect(metadata, greaterThanOrEqualTo(1));
      }
    });
  }
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final mode in [
    'valid',
    'pending',
    'cancel',
    'denied',
    'secondary',
    'handoff_cancel',
  ]) {
    test('real session resource-first delivery: $mode', () async {
      final dir = await Directory.systemTemp.createTemp(
        'subtitle-client-test-',
      );
      final variants = ValueNotifier(const SubtitleVariantOptions());
      final f = data.fixture();
      final release = Completer<http.Response>();
      var gets = 0;
      var observations = 0;
      final descriptor = {
        'id': f.descriptor.id,
        'version': f.descriptor.version,
        'referenceVersion': f.descriptor.referenceVersion,
        'sourceLanguage': 'en',
        'bytes': f.raw.length,
        'variantIds': [data.variant],
        'identityVerified': true,
        'deliveryAllowed': true,
      };
      Future<http.Response> respond(http.Request request) async {
        if (request.method == 'POST' &&
            request.url.path.endsWith('/sessions')) {
          expect(
            jsonDecode(request.body)['features'],
            contains('resourceTimelineV1'),
          );
          return http.Response(
            jsonEncode({
              'session': '1' * 32,
              'source': 'https://media.example.org/movie.m3u8',
              'programmeKey': 'programme',
              'programme': {
                'key': 'programme',
                'imdbId': 'tt1416801',
                'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 300,
              },
              'resourceTimelineV1': true,
              'windows': [],
              'subtitleStatus': {
                'phase': 'synchronizing',
                'candidateCount': 1,
                'resourceLanguages': ['en'],
                'variantCandidates': [],
              },
              'resourceManifest': {
                'programmeKey': 'programme',
                'state': mode == 'pending' ? 'pending' : 'available',
                'resources': mode == 'pending'
                    ? []
                    : [
                        descriptor,
                        if (mode == 'secondary')
                          {...descriptor, 'id': 'd' * 64, 'version': 'e' * 64},
                      ],
              },
            }),
            200,
          );
        }
        if (request.url.path.contains('/resources/')) {
          gets++;
          if (gets == 2) return http.Response('', 404);
          return release.future;
        }
        if (request.url.path.endsWith('/observations')) observations++;
        return http.Response('{}', 200);
      }

      final client = MockClient(respond);
      final cache = LocalSubtitleResourceCache(
        directory: () async {
          if (mode == 'secondary') {
            // Deterministic slow storage, including a cold directory lookup.
            await Future<void>.delayed(const Duration(milliseconds: 150));
          }
          return dir;
        },
      );
      final audio = ClientAudioSubtitles(
        _Player(),
        Uri.parse('https://bobtv.briconbric.com/api/v1/subtitles/client/'),
        (_) => null,
        client: client,
        resourceCache: cache,
        variantOptions: variants,
        onChanged: () {},
      );
      var disposed = false;
      addTearDown(() async {
        if (!disposed) await audio.dispose();
        variants.dispose();
        await dir.delete(recursive: true);
      });
      // No native worker is launched in this isolated protocol test.
      audio.clockUnavailable();
      await audio.start('https://media.example.org/movie.m3u8', null);
      if (mode != 'pending') await _awaitFixture(() => gets == 1);
      expect(audio.usesLocalResourceTimeline, true);
      expect(audio.recognitionStarted, false);
      expect(audio.hasDownloadedSubtitleResources, false);
      if (mode == 'pending') {
        expect(gets, 0);
        release.complete(http.Response.bytes(f.raw, 200));
      } else {
        expect(gets, 1);
        if (mode == 'handoff_cancel') {
          final options = ValueNotifier(const SubtitleVariantOptions());
          final next = ClientAudioSubtitles(
            _Player(),
            Uri.parse('https://bobtv.briconbric.com/api/v1/subtitles/client/'),
            (_) => null,
            client: MockClient(respond),
            resourceCache: cache,
            variantOptions: options,
            onChanged: () {},
          );
          next.clockUnavailable();
          await next.start('https://media.example.org/movie.m3u8', null);
          await Future<void>.delayed(const Duration(milliseconds: 10));
          expect(gets, 1);
          await next.dispose();
          options.dispose();
        }
        if (mode == 'cancel' || mode == 'handoff_cancel') {
          await audio.dispose();
          disposed = true;
        }
        release.complete(
          mode == 'denied'
              ? http.Response('', 403)
              : http.Response.bytes(f.raw, 200),
        );
      }
      final valid = mode == 'valid' || mode == 'secondary';
      if (valid) {
        await _awaitFixture(
          () =>
              audio.hasDownloadedSubtitleResources &&
              audio.recognitionStarted &&
              (mode != 'secondary' || gets == 2),
        );
      } else {
        await Future<void>.delayed(const Duration(milliseconds: 80));
      }
      expect(audio.hasDownloadedSubtitleResources, valid);
      expect(audio.recognitionStarted, valid);
      expect(audio.localResourceAlignmentProof, isNull);
      expect(observations, 0);
      expect(
        gets,
        mode == 'secondary'
            ? 2
            : mode == 'pending'
            ? 0
            : 1,
      );
    });
  }
  for (final startupMode in ['withdrawal', 'recover']) {
    test('actual asynchronous worker startup: $startupMode', () async {
      final dir = await Directory.systemTemp.createTemp('subtitle-startup-');
      final worker = File('${dir.path}/worker.py');
      final pidFile = File('${dir.path}/worker.pid');
      await worker.writeAsString(
        "#!/usr/bin/env python3\nimport sys,os,time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\ntime.sleep(2)\nprint('{\"ready\":true,\"model\":\"synthetic\"}', flush=True)\nfor line in sys.stdin: pass\n",
      );
      final attempts = File('${dir.path}/attempts');
      if (startupMode == 'recover') {
        await worker.writeAsString(
          "#!/usr/bin/env python3\nimport sys,os\np='${attempts.path}'\nn=int(open(p).read())+1 if os.path.exists(p) else 1\nopen(p,'w').write(str(n))\nopen(sys.argv[1],'w').write(str(os.getpid()))\nif n==1: sys.exit(1)\nprint('{\"ready\":true,\"model\":\"synthetic\"}', flush=True)\nfor line in sys.stdin: pass\n",
        );
      }
      await Process.run('chmod', ['+x', worker.path]);
      final previous = (ClientSubtitleRuntime.asr, ClientSubtitleRuntime.model);
      ClientSubtitleRuntime.asr = worker.path;
      ClientSubtitleRuntime.model = pidFile.path;
      final f = data.fixture();
      final options = ValueNotifier(const SubtitleVariantOptions());
      var withdrawn = false;
      final client = MockClient((request) async {
        if (request.url.path.contains('/resources/')) {
          return http.Response.bytes(f.raw, 200);
        }
        if (request.url.path.endsWith('/search')) {
          withdrawn = true;
          return http.Response('{}', 200);
        }
        return http.Response(
          jsonEncode({
            'session': '2' * 32,
            'source': 'https://media.example.org/movie.m3u8',
            'programmeKey': 'programme',
            'programme': {
              'key': 'programme',
              'imdbId': 'tt1416801',
              'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 300,
            },
            'resourceTimelineV1': true,
            'windows': [],
            'subtitleStatus': {
              'phase': 'synchronizing',
              'candidateCount': 1,
              'resourceLanguages': ['en'],
              'variantCandidates': [],
            },
            'resourceManifest': {
              'programmeKey': 'programme',
              'state': withdrawn ? 'unavailable' : 'available',
              'resources': withdrawn
                  ? []
                  : [
                      {
                        'id': f.descriptor.id,
                        'version': f.descriptor.version,
                        'referenceVersion': f.descriptor.referenceVersion,
                        'sourceLanguage': 'en',
                        'bytes': f.raw.length,
                        'variantIds': [data.variant],
                        'identityVerified': true,
                        'deliveryAllowed': true,
                      },
                    ],
            },
          }),
          200,
        );
      });
      final audio = ClientAudioSubtitles(
        _Player(),
        Uri.parse('https://bobtv.briconbric.com/api/v1/subtitles/client/'),
        (_) => null,
        client: client,
        resourceCache: LocalSubtitleResourceCache(directory: () async => dir),
        variantOptions: options,
        onChanged: () {},
      );
      int? pid;
      addTearDown(() async {
        await audio.dispose();
        options.dispose();
        ClientSubtitleRuntime.asr = previous.$1;
        ClientSubtitleRuntime.model = previous.$2;
        if (pid != null) Process.killPid(pid);
        await dir.delete(recursive: true);
      });
      await audio.start('https://media.example.org/movie.m3u8', null);
      for (var i = 0; i < 60 && !await pidFile.exists(); i++) {
        await Future<void>.delayed(const Duration(milliseconds: 20));
      }
      expect(await pidFile.exists(), true);
      pid = int.parse(await pidFile.readAsString());
      if (startupMode == 'recover') {
        await Future<void>.delayed(const Duration(milliseconds: 150));
        expect(audio.hasDownloadedSubtitleResources, true);
        for (
          var i = 0;
          i < 100 &&
              (!await attempts.exists() ||
                  await attempts.readAsString() != '2');
          i++
        ) {
          await Future<void>.delayed(const Duration(milliseconds: 75));
        }
        await Future<void>.delayed(const Duration(milliseconds: 100));
        pid = int.parse(await pidFile.readAsString());
        expect(await attempts.readAsString(), '2');
        expect(audio.hasDownloadedSubtitleResources, true);
        expect(audio.recognitionStarted, true);
        return;
      }
      expect(audio.recognitionStarted, true);
      expect(await audio.retrySearch('en'), true);
      await Future<void>.delayed(const Duration(milliseconds: 150));
      expect(audio.hasDownloadedSubtitleResources, false);
      expect(audio.recognitionStarted, false);
      // No late-ready message can resurrect the worker after the resource vanished.
      await Future<void>.delayed(const Duration(milliseconds: 2100));
      expect(audio.recognitionStarted, false);
      expect((await Process.run('kill', ['-0', '$pid'])).exitCode, isNot(0));
    }, skip: Platform.isWindows);
  }
  for (final directoryLatency in [
    Duration.zero,
    const Duration(milliseconds: 200),
  ]) {
    test(
      'explicit replacement session admits the next programme once (${directoryLatency.inMilliseconds}ms storage)',
      () async {
        final dir = await Directory.systemTemp.createTemp(
          'subtitle-programme-',
        );
        final options = ValueNotifier(const SubtitleVariantOptions());
        final cache = LocalSubtitleResourceCache(
          directory: () async {
            if (directoryLatency != Duration.zero) {
              await Future<void>.delayed(directoryLatency);
            }
            return dir;
          },
        );
        var switched = false, opens = 0;
        final client = MockClient((request) async {
          if (request.url.path.endsWith('/search')) {
            switched = true;
            return http.Response('{}', 200);
          }
          final key = switched ? 'replacement' : 'programme';
          final f = data.fixture(programme: key);
          if (request.url.path.contains('/resources/')) {
            return http.Response.bytes(f.raw, 200);
          }
          if (request.method == 'POST') opens++;
          return http.Response(
            jsonEncode({
              'session': request.method == 'GET'
                  ? request.url.pathSegments.last
                  : (switched ? '4' : '3') * 32,
              'source': 'https://media.example.org/movie.m3u8',
              'programmeKey': key,
              'programme': {
                'key': key,
                'imdbId': 'tt1416801',
                'stopUtc': DateTime.now().millisecondsSinceEpoch ~/ 1000 + 300,
              },
              'resourceTimelineV1': true,
              'windows': [],
              'subtitleStatus': {
                'candidateCount': 1,
                'resourceLanguages': ['en'],
                'variantCandidates': [],
              },
              'resourceManifest': {
                'programmeKey': key,
                'state': 'available',
                'resources': [
                  {
                    'id': f.descriptor.id,
                    'version': f.descriptor.version,
                    'referenceVersion': f.descriptor.referenceVersion,
                    'sourceLanguage': 'en',
                    'bytes': f.raw.length,
                    'variantIds': [data.variant],
                    'identityVerified': true,
                    'deliveryAllowed': true,
                  },
                ],
              },
            }),
            200,
          );
        });
        final audio = ClientAudioSubtitles(
          _Player(),
          Uri.parse('https://bobtv.briconbric.com/api/v1/subtitles/client/'),
          (_) => null,
          client: client,
          resourceCache: cache,
          variantOptions: options,
          onChanged: () {},
        );
        audio.clockUnavailable();
        addTearDown(() async {
          await audio.dispose();
          options.dispose();
          await dir.delete(recursive: true);
        });
        await audio.start('https://media.example.org/movie.m3u8', null);
        await _awaitFixture(() => audio.hasDownloadedSubtitleResources);
        expect(audio.hasDownloadedSubtitleResources, true);
        await audio.retrySearch('en');
        await _awaitFixture(
          () =>
              opens == 2 &&
              cache.downloads == 2 &&
              audio.hasDownloadedSubtitleResources,
        );
        expect(opens, 2);
        expect(cache.downloads, 2);
        expect(audio.hasDownloadedSubtitleResources, true);
      },
    );
  }
}
