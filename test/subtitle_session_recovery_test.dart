import 'dart:convert';

import 'package:clubtivi/features/player/client_audio_subtitles.dart';
import 'package:clubtivi/features/player/subtitle_status.dart';
import 'package:clubtivi/features/player/subtitle_variants.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:media_kit/media_kit.dart';

class _Player extends Fake implements Player {}

void main() {
  for (final scenario in ['server', 'player', 'outage']) {
    test('subtitle session rejection handling: $scenario', () async {
      final requests = <Map>[];
      final client = MockClient((request) async {
        requests.add(jsonDecode(request.body) as Map);
        return scenario == 'outage'
            ? http.Response('gateway unavailable', 502)
            : http.Response('{"error":"unsupported_or_stale_programme"}', 404);
      });
      final options = ValueNotifier(const SubtitleVariantOptions());
      final audio = ClientAudioSubtitles(
        _Player(),
        Uri.parse('https://bobtv.briconbric.com/api/v1/subtitles/client/'),
        (_) => null,
        client: client,
        variantOptions: options,
        onChanged: () {},
      );
      addTearDown(() async {
        await audio.dispose();
        options.dispose();
      });
      const source = 'https://media.example.org/live.m3u8';
      final programme = {
        'key': 'test',
        'programmeSourceId': 'verified',
        if (scenario == 'player') 'contextKind': 'player-epg-v1',
      };
      await expectLater(audio.start(source, programme), throwsA(isA<Exception>()));
      expect(requests.first['programme'], programme);
      expect(requests, hasLength(scenario == 'server' ? 2 : 1));
      if (scenario == 'server') {
        expect(requests.last['source'], source);
        expect(requests.last['programme'], isNull);
      }
      expect(
        audio.phase,
        scenario == 'outage'
            ? SubtitlePhase.serviceUnavailable
            : SubtitlePhase.programmeUnavailable,
      );
    });
  }
}
