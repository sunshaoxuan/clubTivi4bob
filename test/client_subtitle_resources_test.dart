import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:media_kit/media_kit.dart';
import 'package:clubtivi/features/player/client_audio_subtitles.dart';
import 'package:clubtivi/features/player/local_subtitle_resources.dart';
import 'package:clubtivi/features/player/subtitle_variants.dart';
import 'local_subtitle_alignment_test.dart' as data;

class _Player extends Fake implements Player {
  @override
  PlatformPlayer? get platform => null;
  @override
  PlayerState get state => const PlayerState();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final mode in ['valid', 'pending', 'cancel', 'denied', 'secondary']) {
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
      final client = MockClient((request) async {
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
      });
      final audio = ClientAudioSubtitles(
        _Player(),
        Uri.parse('https://bobtv.briconbric.com/api/v1/subtitles/client/'),
        (_) => null,
        client: client,
        resourceCache: LocalSubtitleResourceCache(directory: () async => dir),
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
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(audio.usesLocalResourceTimeline, true);
      expect(audio.recognitionStarted, false);
      expect(audio.hasDownloadedSubtitleResources, false);
      if (mode == 'pending') {
        expect(gets, 0);
        release.complete(http.Response.bytes(f.raw, 200));
      } else {
        expect(gets, 1);
        if (mode == 'cancel') {
          await audio.dispose();
          disposed = true;
        }
        release.complete(
          mode == 'denied'
              ? http.Response('', 403)
              : http.Response.bytes(f.raw, 200),
        );
      }
      await Future<void>.delayed(const Duration(milliseconds: 80));
      final valid = mode == 'valid' || mode == 'secondary';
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
}
