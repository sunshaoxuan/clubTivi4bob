import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/features/player/live_subtitle_timeline.dart';

void main() {
  test('recognition waits for a verified renderable subtitle track', () {
    final candidateOnly = LiveSubtitleTimeline('session', 'route', [
      {
        'start': 0,
        'end': 30,
        'state': 'LOCKED',
        'program': 'film',
        'asset': 'cut',
        'tracks': [
          {
            'language': 'en',
            'verified': false,
            'cues': [
              {'start': 0, 'end': 2, 'text': 'Candidate only'},
            ],
          },
        ],
      },
    ]);
    expect(candidateOnly.hasRenderableTrack('en'), isFalse);

    final emptyCue = LiveSubtitleTimeline('session', 'route', [
      {
        'start': 0,
        'end': 30,
        'state': 'LOCKED',
        'program': 'film',
        'asset': 'cut',
        'tracks': [
          {
            'language': 'en',
            'verified': true,
            'cues': [
              {'start': 0, 'end': 2, 'text': '  '},
            ],
          },
        ],
      },
    ]);
    expect(emptyCue.hasRenderableTrack('en'), isFalse);

    final ready = LiveSubtitleTimeline('session', 'route', [
      {
        'start': 0,
        'end': 30,
        'state': 'LOCKED',
        'program': 'film',
        'asset': 'cut',
        'tracks': [
          {
            'language': 'en',
            'verified': true,
            'cues': [
              {'start': 0, 'end': 2, 'text': 'Candidate ready'},
            ],
          },
        ],
      },
    ]);
    expect(ready.hasRenderableTrack('en'), isTrue);
  });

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
              {'start': 24.0, 'end': 28.0, 'text': 'We should leave right now'},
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

  test('local alignment ignores an unverified duplicate track', () {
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
            'variantId': 'unverified',
            'verified': false,
            'cues': [
              {'start': 20.0, 'end': 24.0, 'text': 'We should leave right now'},
            ],
          },
          {
            'language': 'en',
            'variantId': 'verified',
            'verified': true,
            'cues': [
              {'start': 24.0, 'end': 28.0, 'text': 'We should leave right now'},
            ],
          },
        ],
      },
    ]);
    expect(
      timeline.estimateLocalOffset(
        [
          {'word': 'We', 'start': 1.0},
          {'word': 'should', 'start': 1.5},
          {'word': 'leave', 'start': 2.0},
          {'word': 'right', 'start': 2.5},
        ],
        15.0,
        variantId: 'verified',
      ),
      closeTo(8.0, .001),
    );
  });

  test('local alignment rejects a phrase that starts inside a long cue', () {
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
            'variantId': 'verified',
            'verified': true,
            'cues': [
              {
                'start': 20.0,
                'end': 28.0,
                'text': 'Earlier words We should leave right now',
              },
            ],
          },
        ],
      },
    ]);
    expect(
      timeline.estimateLocalOffset(
        [
          {'word': 'We', 'start': 1.0},
          {'word': 'should', 'start': 1.5},
          {'word': 'leave', 'start': 2.0},
          {'word': 'right', 'start': 2.5},
        ],
        15.0,
        variantId: 'verified',
      ),
      isNull,
    );
  });

  test('local alignment uses the same Chinese fallback track as rendering', () {
    final timeline = LiveSubtitleTimeline('s', 'route', [
      {
        'start': 0.0,
        'end': 60.0,
        'state': 'LOCKED',
        'program': 'film',
        'asset': 'asset',
        'tracks': [
          {
            'language': 'zh-TW',
            'variantId': 'zh-tw',
            'verified': true,
            'cues': [
              {'start': 24.0, 'end': 28.0, 'text': 'We should leave right now'},
            ],
          },
          {
            'language': 'en',
            'variantId': 'en',
            'verified': true,
            'cues': [
              {'start': 40.0, 'end': 44.0, 'text': 'We should leave right now'},
            ],
          },
        ],
      },
    ]);
    final language = timeline.renderedLanguageAt(15.0, 'zh-CN');
    expect(language, 'zh-TW');
    expect(
      timeline.estimateLocalOffset(
        [
          {'word': 'We', 'start': 1.0},
          {'word': 'should', 'start': 1.5},
          {'word': 'leave', 'start': 2.0},
          {'word': 'right', 'start': 2.5},
        ],
        15.0,
        language: language,
      ),
      closeTo(8.0, .001),
    );
  });

  test('local alignment supports unspaced CJK cue text', () {
    final timeline = LiveSubtitleTimeline('s', 'route', [
      {
        'start': 0.0,
        'end': 60.0,
        'state': 'LOCKED',
        'program': 'film',
        'asset': 'asset',
        'tracks': [
          {
            'language': 'zh-CN',
            'variantId': 'zh',
            'verified': true,
            'cues': [
              {'start': 20.0, 'end': 24.0, 'text': '我们现在走'},
            ],
          },
        ],
      },
    ]);
    expect(
      timeline.estimateLocalOffset(
        [
          {'word': '我们', 'start': 1.0},
          {'word': '现在', 'start': 1.5},
          {'word': '走', 'start': 2.0},
        ],
        15.0,
        variantId: 'zh',
      ),
      closeTo(4.0, .001),
    );
  });
}
