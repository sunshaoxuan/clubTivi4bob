import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/features/player/live_subtitle_timeline.dart';

void main() {
  test('local alignment finds one unique four-word cue anchor', () {
    final timeline = LiveSubtitleTimeline('s', 'route', [
      {
        'start': 0.0,
        'end': 60.0,
        'state': 'LOCKED',
        'program': 'film',
        'asset': 'asset',
        'tracks': [
          {
            'language': 'en',
            'variantId': 'en',
            'verified': true,
            'cues': [
              {'start': 20.0, 'end': 24.0, 'text': 'We should leave right now'},
            ],
          },
        ],
      },
    ]);
    expect(
      timeline.estimateLocalOffset([
        {'word': 'We', 'start': 1.0},
        {'word': 'should', 'start': 1.5},
        {'word': 'leave', 'start': 2.0},
        {'word': 'right', 'start': 2.5},
      ], 15.0),
      closeTo(4.0, .001),
    );
  });

  test('local alignment waits when an anchor is ambiguous', () {
    final timeline = LiveSubtitleTimeline('s', 'route', [
      {
        'start': 0.0,
        'end': 60.0,
        'state': 'LOCKED',
        'program': 'film',
        'asset': 'asset',
        'tracks': [
          {
            'language': 'en',
            'variantId': 'en',
            'verified': true,
            'cues': [
              {'start': 20.0, 'end': 24.0, 'text': 'We should leave right now'},
              {'start': 40.0, 'end': 44.0, 'text': 'We should leave right now'},
            ],
          },
        ],
      },
    ]);
    expect(
      timeline.estimateLocalOffset([
        {'word': 'We', 'start': 1.0},
        {'word': 'should', 'start': 1.5},
        {'word': 'leave', 'start': 2.0},
        {'word': 'right', 'start': 2.5},
      ], 15.0),
      isNull,
    );
  });
}
