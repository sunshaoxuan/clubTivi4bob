import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/data/datasources/parsers/m3u_parser.dart';
import 'package:clubtivi/data/models/channel.dart';

void main() {
  late M3uParser parser;

  setUp(() {
    parser = M3uParser();
  });

  group('M3uParser', () {
    test('parses basic M3U Plus playlist', () {
      const content = '''#EXTM3U
#EXTINF:-1 tvg-id="ESPN.us" tvg-name="ESPN HD" tvg-logo="http://logo.com/espn.png" group-title="Sports",ESPN HD
http://example.com/live/espn
#EXTINF:-1 tvg-id="CNN.us" tvg-name="CNN" group-title="News",CNN International
http://example.com/live/cnn
''';

      final result = parser.parse(content, providerId: 'test-provider');

      expect(result.channelCount, 2);
      expect(result.hasErrors, false);

      final espn = result.channels[0];
      expect(espn.name, 'ESPN HD');
      expect(espn.tvgId, 'ESPN.us');
      expect(espn.tvgLogo, 'http://logo.com/espn.png');
      expect(espn.groupTitle, 'Sports');
      expect(espn.streamUrl, 'http://example.com/live/espn');

      final cnn = result.channels[1];
      expect(cnn.name, 'CNN International');
      expect(cnn.tvgId, 'CNN.us');
      expect(cnn.groupTitle, 'News');
    });

    test('parses channel numbers from tvg-chno', () {
      const content = '''#EXTM3U
#EXTINF:-1 tvg-id="ABC.us" tvg-chno="7",ABC
http://example.com/live/abc
''';

      final result = parser.parse(content, providerId: 'p1');
      expect(result.channels[0].channelNumber, 7);
    });

    test('detects VOD from group-title', () {
      const content = '''#EXTM3U
#EXTINF:-1 group-title="VOD | Action",The Matrix
http://example.com/movie/123.mp4
''';

      final result = parser.parse(content, providerId: 'p1');
      expect(result.channels[0].streamType, StreamType.vod);
    });

    test('detects VOD from Xtream URL pattern', () {
      const content = '''#EXTM3U
#EXTINF:-1 tvg-name="Inception",Inception
http://example.com/movie/user/pass/456.mp4
''';

      final result = parser.parse(content, providerId: 'p1');
      expect(result.channels[0].streamType, StreamType.vod);
    });

    test('detects series from group-title', () {
      const content = '''#EXTM3U
#EXTINF:-1 group-title="Series | Drama",Breaking Bad S01E01
http://example.com/series/user/pass/789.mp4
''';

      final result = parser.parse(content, providerId: 'p1');
      expect(result.channels[0].streamType, StreamType.series);
    });

    test('handles missing #EXTM3U header gracefully', () {
      const content = '''#EXTINF:-1,Test Channel
http://example.com/test
''';

      final result = parser.parse(content, providerId: 'p1');
      expect(result.channelCount, 1);
      expect(result.hasErrors, true);
    });

    test('generates stable IDs from tvg-id', () {
      const content = '''#EXTM3U
#EXTINF:-1 tvg-id="ESPN.us",ESPN
http://example.com/espn
''';

      final result = parser.parse(content, providerId: 'myProvider');
      expect(result.channels[0].id, 'myProvider_ESPN.us');
    });

    test('skips entries without a name', () {
      const content = '''#EXTM3U
#EXTINF:-1,
http://example.com/empty
#EXTINF:-1,Valid Channel
http://example.com/valid
''';

      final result = parser.parse(content, providerId: 'p1');
      expect(result.channelCount, 1);
      expect(result.channels[0].name, 'Valid Channel');
    });

    test('keeps catalog routes with the same EPG ID independently', () {
      const content = '''#EXTM3U
#EXTINF:-1 bobtv-route-id="route-aaaaaaaaaaaaaaaaaaaaaaaa" tvg-id="regional" group-title="Movies",Regional [Geo-blocked]
https://media.example.org/a.m3u8
#EXTINF:-1 bobtv-route-id="route-bbbbbbbbbbbbbbbbbbbbbbbb" tvg-id="regional" group-title="Movies",Regional [IPv6]
https://[2606:4700:4700::1111]/b.m3u8
#EXTINF:-1 bobtv-route-id="route-cccccccccccccccccccccccc" group-title="Series",IPTV [IPTV Multicast]
rtp://239.76.0.1:1234
''';
      final result = parser.parse(content, providerId: 'catalog');
      expect(result.hasErrors, false);
      expect(result.channels.map((c) => c.id).toSet(), {
        'catalog_route-aaaaaaaaaaaaaaaaaaaaaaaa',
        'catalog_route-bbbbbbbbbbbbbbbbbbbbbbbb',
        'catalog_route-cccccccccccccccccccccccc',
      });
      expect(
        result.channels.take(2).map((c) => c.tvgId),
        everyElement('regional'),
      );
      expect(
        result.channels.map((c) => c.streamType),
        everyElement(StreamType.live),
      );
      expect(result.channels[0].displayName, 'Regional [Geo-blocked]');
      expect(result.channels[1].displayName, 'Regional [IPv6]');
      expect(result.channels[2].streamUrl, 'rtp://239.76.0.1:1234');
      expect(
        parser.parse(content, providerId: 'catalog').channels.map((c) => c.id),
        result.channels.map((c) => c.id),
      );
    });

    test('invalid catalog IDs retain ordinary provider semantics', () {
      for (final routeId in [
        'route-short',
        'route-Zaaaaaaaaaaaaaaaaaaaaaaa',
        'other',
      ]) {
        final content =
            '''#EXTM3U
#EXTINF:-1 bobtv-route-id="$routeId" tvg-id="original" group-title="Movies",Film
https://media.example.org/movie.mp4
''';
        final channel = parser.parse(content, providerId: 'p').channels.single;
        expect(channel.id, 'p_original');
        expect(channel.streamType, StreamType.vod);
      }
    });

    test('preserves commas and keeps display text out of attributes', () {
      const content = '''#EXTM3U
#EXTINF:-1 tvg-id="original" tvg-name="" group-title="Music, Arts",Arts, Culture tvg-id="display"
https://media.example.org/arts.m3u8
''';
      final channel = parser.parse(content, providerId: 'p').channels.single;
      expect(channel.name, 'Arts, Culture tvg-id="display"');
      expect(channel.groupTitle, 'Music, Arts');
      expect(channel.tvgId, 'original');
      expect(channel.id, 'p_original');
    });
  });
}
