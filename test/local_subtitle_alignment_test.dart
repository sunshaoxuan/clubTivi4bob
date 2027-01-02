import 'dart:convert';
import 'dart:async';
import 'dart:io';
import 'dart:typed_data';
import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/features/player/local_subtitle_resources.dart';
import 'package:clubtivi/features/player/local_subtitle_alignment.dart';

const phrases = [
  'This is our first sentence',
  'We should go back home',
  'Leave this place right now',
  'Do you remember that promise',
];
final id = 'a' * 64, reference = 'b' * 64, variant = 'c' * 64;

({
  DownloadedSubtitleResource resource,
  Uint8List raw,
  SubtitleResourceDescriptor descriptor,
})
fixture({
  String programme = 'programme',
  double rate = 1,
  bool repeated = false,
  void Function(Map<String, dynamic>)? edit,
}) {
  final cues = List.generate(
    4,
    (i) => <String, dynamic>{
      'index': i,
      'start': 1200.0 + 10 * i * rate,
      'end': 1204.0 + 10 * i * rate,
      'text': repeated ? phrases[0] : phrases[i],
    },
  );
  final body = <String, dynamic>{
    'schemaVersion': 1,
    'programmeKey': programme,
    'imdbId': 'tt1416801',
    'id': id,
    'sourceLanguage': 'en',
    'referenceVersion': reference,
    'tracks': [
      {
        'language': 'en',
        'variantId': variant,
        'version': reference,
        'alignmentReference': true,
        'generated': false,
        'cues': cues,
      },
    ],
  };
  edit?.call(body);
  final raw = Uint8List.fromList(utf8.encode(jsonEncode(body)));
  final descriptor = SubtitleResourceDescriptor.parse({
    'id': id,
    'version': sha256.convert(raw).toString(),
    'referenceVersion': body['referenceVersion'],
    'sourceLanguage': body['sourceLanguage'],
    'bytes': raw.length,
    'variantIds': [
      for (final track in body['tracks'] as List)
        if (track['variantId'] != null) track['variantId'],
    ],
    'identityVerified': true,
    'deliveryAllowed': true,
  });
  return (
    resource: DownloadedSubtitleResource.decode(raw, descriptor, programme),
    raw: raw,
    descriptor: descriptor,
  );
}

List<Map<String, Object>> words(
  int cue, {
  double at = 0,
  double confidence = .99,
}) => List.generate(
  phrases[cue].split(' ').length,
  (i) => {
    'word': phrases[cue].split(' ')[i],
    'start': at + i * .4,
    'end': at + i * .4 + .3,
    'probability': confidence,
  },
);

LocalSubtitleAlignment model({
  bool installed = true,
  DownloadedSubtitleResource? resource,
}) {
  final value = LocalSubtitleAlignment()
    ..configure('session:source', 'programme', 'en', null)
    ..setPlayback(1, 'asset', ad: false);
  if (installed) value.install([resource ?? fixture().resource]);
  return value;
}

void hear(
  LocalSubtitleAlignment value,
  int cue,
  double start,
  double at, {
  int epoch = 1,
  String asset = 'asset',
  String language = 'en',
  double confidence = .99,
}) => value.observe(
  words(cue, at: at, confidence: confidence),
  start,
  start + 12,
  epoch: epoch,
  asset: asset,
  audioLanguage: language,
);

void main() {
  for (final mode in ['agree', 'drift', 'weak', 'repeated', 'reversed', 'ad']) {
    test('sparse timestamps $mode', () {
      final x = model(
        resource: fixture(
          edit: (body) {
            final c = body['tracks'][0]['cues'];
            c[0]['text'] = 'Compass through stormy mountain passages';
            c[1]['text'] = 'Silver crosses frozen river waters';
            if (mode == 'repeated') c[2]['text'] = c[0]['text'];
          },
        ).resource,
      );
      void feed(int start, List<String> terms) => x.observe(
        [
          for (var i = 0; i < terms.length; i++)
            {
              'word': terms[i],
              'start': i * .32,
              'probability': mode == 'weak' ? .35 : .95,
            },
        ],
        start.toDouble(),
        start + 3.0,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      feed(5, ['Compass', 'noise', 'stormy', 'noise', 'passages']);
      expect(x.locked, isFalse);
      if (mode == 'ad') {
        x.setPlayback(1, 'asset', ad: true);
        x.setPlayback(1, 'asset', ad: false);
      }
      feed(mode == 'drift' ? 17 : 15, [
        'Silver',
        'noise',
        mode == 'reversed' ? 'waters' : 'frozen',
        'noise',
        mode == 'reversed' ? 'frozen' : 'waters',
      ]);
      expect(x.locked, mode == 'agree');
      if (mode == 'agree') expect(x.textAt(15.3), contains('Silver'));
    });
  }

  test(
    'late direct display reuses English proof, withdrawal and mismatches are safe',
    () async {
      Uint8List srt(bool english) => Uint8List.fromList(
        utf8.encode(
          List.generate(
            3,
            (i) =>
                '${i + 1}\n00:00:${i}0,000 --> 00:00:${i}4,000\n${english ? phrases[i] : "中文字幕$i"}',
          ).join('\n\n'),
        ),
      );
      final en = srt(true), zh = srt(false);
      Map<String, dynamic> info(bool original) => <String, dynamic>{
        'identityVerified': true,
        'deliveryAllowed': false,
        'sourceLanguage': original ? 'en' : 'zh-CN',
        'variantIds': [original ? variant : 'e' * 64],
        'id': original ? id : 'd' * 64,
        'version': sha256.convert(original ? en : zh).toString(),
        'referenceVersion': original ? reference : 'f' * 64,
        'originalSrt': {
          'fileId': original ? '123' : '456',
          'imdbId': 'tt1416801',
          'cueCount': 3,
        },
      };
      final cache = LocalSubtitleResourceCache();
      final english = await cache.load(
        SubtitleResourceDescriptor.parse(info(true)),
        'programme',
        () async => en,
      );
      final model = LocalSubtitleAlignment()
        ..configure('s', 'programme', 'zh-CN', null)
        ..setPlayback(1, 'asset', ad: false)
        ..install([english]);
      hear(model, 0, 0, 0);
      hear(model, 1, 8, 2);
      final proof = model.proof!;
      expect(model.textAt(10.5), phrases[1]);
      final row = info(true)
        ..['variantIds'] = [variant, 'e' * 64]
        ..['displaySrt'] = info(false);
      final cat = info(false);
      cat['originalSrt']['fileId'] = 'cat:515/Film.2011-[TEST].ENG-zh-CN.srt';
      final catDisplay = SubtitleResourceDescriptor.parse({
        ...row,
        'displaySrt': cat,
      }).display!;
      expect(
        DownloadedSubtitleResource.decode(
          zh,
          catDisplay,
          'programme',
        ).reference.cues.length,
        3,
      );
      for (final bad in [
        'cat:1/../file-zh-CN.srt',
        'cat:1/file-en.srt',
        'cat:1/file-zh-CN.srt?x',
        'cat:1/%2Ffile-zh-CN.srt',
        'https://example.com/x',
      ]) {
        cat['originalSrt']['fileId'] = bad;
        expect(
          () => SubtitleResourceDescriptor.parse(cat),
          throwsFormatException,
        );
      }
      final paired = SubtitleResourceDescriptor.parse(row);
      final base = await cache.load(
        paired,
        'programme',
        () async => fail('re-downloaded English'),
      );
      model.install([base]);
      final target = await cache.load(
        paired.display!,
        'programme',
        () async => zh,
      );
      model.install([base.withDisplay(target)]);
      expect(model.proof, same(proof));
      expect(model.textAt(10.5), '中文字幕1');
      expect(model.displayLanguage, 'zh-CN');
      final both = base.withDisplay(target);
      final replacement = SubtitleResourceDescriptor.parse({
        ...row,
        'displaySrt': {...info(false), 'version': '9' * 64},
      });
      for (final next in [replacement, english.descriptor]) {
        final retained = both.retainFor(next)!;
        expect(retained.tracks, hasLength(1));
        model.install([retained]);
        expect(model.proof, same(proof));
        expect(model.displayLanguage, 'en');
      }
      expect(
        both.retainFor(
          SubtitleResourceDescriptor.parse({
            ...info(true),
            'version': '8' * 64,
          }),
        ),
        isNull,
      );
      expect(model.proof, same(proof));
      expect(model.textAt(10.5), phrases[1]);
      expect(
        () => base.withDisplay(
          DownloadedSubtitleResource.decode(zh, paired.display!, 'other'),
        ),
        throwsFormatException,
      );
      row['displaySrt']['originalSrt']['imdbId'] = 'tt1234567';
      expect(
        () => SubtitleResourceDescriptor.parse(row),
        throwsFormatException,
      );
    },
  );
  for (final kind in ['repeat', 'low', 'reversed', 'wrong', 'ok']) {
    test('short line into longer dialogue: $kind', () {
      final f = fixture(
        edit: (body) {
          final cues = body['tracks'][0]['cues'];
          cues[0]['text'] = 'Take my hand';
          cues[0]['end'] = 1201.8;
          cues[1]['text'] = 'Watch your step now';
          cues[1]['start'] = 1202.0;
          if (kind == 'repeat') cues[3]['text'] = 'Please take my hand again';
        },
      );
      final value = model(resource: f.resource);
      final tokens = 'take my hand watch your step'.split(' ');
      value.observe(
        [
          for (var i = 0; i < 6; i++)
            {
              'word': i == 4 && kind == 'wrong' ? 'one' : tokens[i],
              'start': i == 1 && kind == 'reversed'
                  ? 1.2
                  : (i < 3 ? 0 : 2) + (i % 3) * .4,
              'probability': i == 2 && kind == 'low' ? 0.6 : 0.97,
            },
        ],
        0,
        4,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      expect(value.locked, kind == 'ok');
    });
  }
  test('correct a repeated onset only with two other agreeing cues', () {
    // Retained numeric onset trace. Text is synthetic. The recognizer
    // reported the same prefix twice, 2.395 s apart, in one decode.
    final f = fixture(
      edit: (body) {
        final cues = body['tracks'][0]['cues'];
        for (var i = 0; i < 4; i++) {
          final t = [3565.041, 3581.558, 3584.127, 3619.562][i];
          cues[i]['start'] = t;
          cues[i]['end'] = t + 2;
        }
      },
    );
    final value = model(resource: f.resource);
    hear(value, 0, 74.419875, 6.98);
    hear(value, 0, 77.2845, 4.1);
    value.observe(
      [...words(1, at: 7.085).take(4), ...words(1, at: 9.48).take(4)],
      88.425625,
      98.985625,
      epoch: 1,
      asset: 'asset',
      audioLanguage: 'en',
    );
    expect(value.locked, isFalse);
    value.observe(
      [...words(1, at: 6), ...words(2, at: 9.16)],
      90.985625,
      101.3323125,
      epoch: 1,
      asset: 'asset',
      audioLanguage: 'en',
    );
    expect(value.locked, isTrue);
    expect(value.proof!.anchors, 3);
    expect(value.textAt(100.4), phrases[2]);
    final proof = value.proof;
    hear(value, 1, 95.679, 2.22);
    expect(value.proof, same(proof));
  });

  test('revised fourth onset recovers without waiting for another cue', () {
    final value = model();
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    hear(value, 2, 18, 2);
    expect(value.proof!.anchors, 3);
    hear(value, 3, 24, 4.5);
    expect(value.locked, isFalse);
    hear(value, 3, 25, 4);
    expect(value.locked, isFalse);
    hear(value, 3, 26, 4);
    expect(value.proof!.anchors, 4);
    expect(value.textAt(30.5), phrases[3]);
  });

  test('an overlap cannot replace a conflicting cue on one witness', () {
    final value = model();
    hear(value, 0, 0, 1);
    hear(value, 1, 5, 4);
    hear(value, 1, 8, 3);
    expect(value.locked, isFalse);
    value.clearClock();
    hear(value, 2, 19, 2);
    expect(value.locked, isFalse);
  });

  for (final gap in [0.0, .7]) {
    test('short adjacent lines with timing discrepancy $gap', () {
      final f = fixture(
        edit: (body) {
          final cues = body['tracks'][0]['cues'];
          cues[0]['text'] = 'Take my hand';
          cues[0]['end'] = 1201.8;
          cues[1]['text'] = 'Watch your step';
          cues[1]['start'] = 1202.0;
        },
      );
      final value = model(resource: f.resource);
      final tokens = 'take my hand watch your step'.split(' ');
      value.observe(
        [
          for (var i = 0; i < tokens.length; i++)
            {
              'word': tokens[i],
              'start': (i < 3 ? 0 : 2 + gap) + (i % 3) * .4,
              'probability': .98,
            },
        ],
        0,
        4,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      expect(value.locked, gap == 0);
      if (gap == 0) expect(value.textAt(2.2), 'Watch your step');
    });
  }
  test('a separately proven preferred edition replaces an English fallback', () {
    final original = fixture().resource;
    final preferred = fixture(
      edit: (body) {
        body['referenceVersion'] = 'd' * 64;
        final english = (body['tracks'] as List).single as Map<String, dynamic>;
        english['version'] = 'd' * 64;
        english['variantId'] = '1' * 64;
        for (final cue in english['cues'] as List) {
          cue['start'] = (cue['start'] as num) + 100;
          cue['end'] = (cue['end'] as num) + 100;
          if ((cue['index'] as int) < 2) {
            cue['text'] = 'Different unobserved cue ${cue['index']}';
          }
        }
        (body['tracks'] as List).add({
          'language': 'ja',
          'variantId': 'f' * 64,
          'version': 'e' * 64,
          'alignmentReference': false,
          'generated': false,
          'cues': [
            for (final cue in english['cues'] as List)
              {...cue as Map<String, dynamic>, 'text': '合成字幕 ${cue['index']}'},
          ],
        });
      },
    ).resource;
    final value = model(installed: false)
      ..configure('session:source', 'programme', 'ja', null)
      ..install([original]);
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    expect(value.displayLanguage, 'en');
    value.install([original, preferred]);
    // Merely downloading the requested language cannot inherit another cut's clock.
    expect(value.displayLanguage, 'en');
    expect(value.proof!.version, original.descriptor.version);
    hear(value, 2, 20, 0);
    expect(value.displayLanguage, 'en');
    hear(value, 3, 28, 2);
    expect(value.displayLanguage, 'ja');
    expect(value.proof!.version, preferred.descriptor.version);
    expect(value.textAt(30.5), '合成字幕 3');
    // Explicit selection still excludes a different independently proven edition.
    value.configure('session:source', 'programme', 'ja', variant);
    value.install([original, preferred]);
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    hear(value, 2, 20, 0);
    hear(value, 3, 28, 2);
    expect(value.proof!.version, original.descriptor.version);
    expect(value.displayLanguage, 'en');
  });
  test(
    'manual generated display keeps an independent original acoustic track',
    () {
      const lines = [
        '東京駅まで歩いて行きましょう',
        '今夜は雪になるかもしれません',
        '窓の外には星が見えています',
        '私たちは明日ここを出発します',
      ];
      final ai = 'f' * 64;
      final resource = fixture(
        edit: (body) {
          final english = (body['tracks'] as List).single;
          Map<String, dynamic> track(bool generated) => {
            'language': 'ja',
            'variantId': generated ? ai : 'd' * 64,
            'version': (generated ? '1' : 'e') * 64,
            'alignmentReference': false,
            'generated': generated,
            'cues': List.generate(
              4,
              (i) => {
                'index': i,
                'start': 1200.0 + i * 10,
                'end': 1204.0 + i * 10,
                'text': generated ? 'AI表示$i' : lines[i],
              },
            ),
          };
          body['tracks'] = [english, track(false), track(true)];
        },
      ).resource;
      final value = model(resource: resource);
      value.configure('session:source', 'programme', 'en', ai);
      value.install([resource]);
      for (var i = 0; i < 2; i++) {
        value.observe(
          [
            {'word': lines[i], 'start': 0.0, 'end': 1.0, 'probability': .99},
          ],
          i * 10.0,
          i * 10.0 + 6,
          epoch: 1,
          asset: 'asset',
          audioLanguage: 'ja',
        );
      }
      expect(value.locked, true);
      expect(value.textAt(10.5), 'AI表示1');
      expect(
        () => fixture(
          edit: (body) {
            final old = (body['tracks'] as List).single;
            body['tracks'] = [
              old,
              {...old, 'variantId': '2' * 64},
            ];
          },
        ),
        throwsFormatException,
      );
    },
  );
  for (final canceled in [true, false]) {
    test(
      'pending cache fetch cancellation is scoped; canceled=$canceled',
      () async {
        final dir = await Directory.systemTemp.createTemp(
          'subtitle-cache-generation-',
        );
        addTearDown(() => dir.delete(recursive: true));
        final cache = LocalSubtitleResourceCache(directory: () async => dir),
            f = fixture();
        final old = Completer<Uint8List>(), entered = Completer<void>();
        var freshFetches = 0;
        final first = cache.load(f.descriptor, 'programme', () {
          entered.complete();
          return old.future;
        });
        final firstFailure = expectLater(first, throwsA(isA<Exception>()));
        await entered.future;
        final current = cache.load(f.descriptor, 'programme', () async {
          freshFetches++;
          return f.raw;
        });
        final currentFailure = canceled
            ? null
            : expectLater(current, throwsA(isA<HttpException>()));
        old.completeError(
          canceled
              ? const SubtitleResourceFetchCancelled()
              : const HttpException('synthetic 403'),
        );
        await firstFailure;
        if (canceled) {
          expect((await current).programmeKey, 'programme');
          expect(freshFetches, 1);
        } else {
          await currentFailure;
          expect(freshFetches, 0);
        }
      },
    );
  }
  for (final generated in [false, true]) {
    test(
      'spoken Japanese uses its permitted acoustic track, generated=$generated',
      () {
        const lines = [
          '東京駅まで歩いて行きましょう',
          '今夜は雪になるかもしれません',
          '窓の外には星が見えています',
          '私たちは明日ここを出発します',
        ];
        final resource = fixture(
          edit: (body) {
            final english = (body['tracks'] as List).single as Map;
            body['tracks'] = [
              english,
              <String, dynamic>{
                'language': 'ja',
                'variantId': 'd' * 64,
                'version': 'e' * 64,
                'alignmentReference': false,
                'generated': generated,
                'cues': List.generate(
                  4,
                  (i) => {
                    'index': i,
                    'start': 1200.0 + i * 10,
                    'end': 1204.0 + i * 10,
                    'text': lines[i],
                  },
                ),
              },
            ];
          },
        ).resource;
        final value = model(resource: resource);
        for (var i = 0; i < 2; i++) {
          value.observe(
            [
              {'word': lines[i], 'start': 0.0, 'end': 1.0, 'probability': .99},
            ],
            i * 10.0,
            i * 10.0 + 6,
            epoch: 1,
            asset: 'asset',
            audioLanguage: 'ja',
          );
        }
        expect(value.locked, !generated);
        if (!generated) {
          expect(value.displayLanguage, 'en');
          expect(value.textAt(10.5), phrases[1]);
        }
      },
    );
  }
  test(
    'English fallback retains its actual display language after local lock',
    () {
      final value = model();
      value.configure('session:source', 'programme', 'ja', null);
      value.install([fixture().resource]);
      hear(value, 0, 0, 0);
      hear(value, 1, 8, 2);
      expect(value.displayLanguage, 'en');
    },
  );
  test('Russian source words can establish the local clock', () {
    const lines = [
      'Мы должны сейчас вернуться домой',
      'Нам пора покинуть это место',
      'Они уже давно ушли отсюда',
    ];
    final resource = fixture(
      edit: (body) {
        body['sourceLanguage'] = 'ru';
        final track = Map<String, dynamic>.from(
          (body['tracks'] as List).single as Map,
        );
        body['tracks'] = [track];
        track['language'] = 'ru';
        track['variantId'] = null;
        track['cues'] = List.generate(
          3,
          (i) => {
            'index': i,
            'start': 100.0 + i * 10,
            'end': 104.0 + i * 10,
            'text': lines[i],
          },
        );
      },
    );
    final value = model(resource: resource.resource);
    for (var i = 0; i < 2; i++) {
      final words = lines[i].split(' ');
      value.observe(
        List.generate(
          words.length,
          (j) => {
            'word': words[j],
            'start': j * .2,
            'end': j * .2 + .1,
            'probability': .99,
          },
        ),
        i * 10.0,
        i * 10.0 + 6,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'ru',
      );
    }
    expect(value.locked, true);
    expect(value.displayLanguage, isNull);
  });
  test('two equally supported different clocks remain ambiguous', () {
    final resource = fixture(
      edit: (body) {
        (body['tracks'] as List).single['cues'] = List.generate(
          6,
          (i) => {
            'index': i,
            'start': 100.0 + i * 10 + (i >= 3 ? 400 : 0),
            'end': 104.0 + i * 10 + (i >= 3 ? 400 : 0),
            'text': 'marker$i alpha beta gamma',
          },
        );
      },
    ).resource;
    final value = model(resource: resource);
    for (var i = 0; i < 6; i++) {
      value.observe(
        List.generate(
          4,
          (j) => {
            'word': j == 0 ? 'marker$i' : ['alpha', 'beta', 'gamma'][j - 1],
            'start': j * .2,
            'end': .1 + j * .2,
            'probability': .99,
          },
        ),
        i * 10.0,
        i * 10.0 + 6,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
    }
    expect(value.locked, false);
    expect(value.textAt(51), '');
  });
  test(
    'measured onset outliers do not poison a consistent film-rate cluster',
    () {
      // Numeric onsets from real QA, with entirely synthetic cue text. The last
      // observation is held out until the independent fit has been asserted.
      const media = [
        5.7463125,
        16.359,
        37.659,
        44.919,
        47.4723125,
        49.879,
        72.105625,
      ];
      const subtitle = [
        4788.48,
        4797.28,
        4819.32,
        4824.72,
        4827.24,
        4829.4,
        4850.8,
      ];
      final resource = fixture(
        edit: (body) {
          (body['tracks'] as List).single['cues'] = List.generate(
            7,
            (i) => {
              'index': i,
              'start': subtitle[i],
              'end': subtitle[i] + 1.5,
              'text': 'marker$i alpha beta gamma',
            },
          );
        },
      ).resource;
      final value = model(resource: resource);
      for (var i = 0; i < 6; i++) {
        value.observe(
          List.generate(
            4,
            (j) => {
              'word': j == 0 ? 'marker$i' : ['alpha', 'beta', 'gamma'][j - 1],
              'start': 1 + j * .2,
              'end': 1.1 + j * .2,
              'probability': .99,
            },
          ),
          media[i] - 1,
          media[i] + 6,
          epoch: 1,
          asset: 'asset',
          audioLanguage: 'en',
        );
      }
      expect(value.locked, true);
      final before = value.proof!;
      expect(before.anchors, 4);
      expect(before.rate, closeTo(.96, .004));
      expect(
        (before.rate * media.last + before.offset - subtitle.last).abs(),
        lessThan(.25),
      );
      value.observe(
        List.generate(
          4,
          (j) => {
            'word': j == 0 ? 'marker6' : ['alpha', 'beta', 'gamma'][j - 1],
            'start': 1 + j * .2,
            'end': 1.1 + j * .2,
            'probability': .99,
          },
        ),
        media.last - 1,
        media.last + 6,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      expect(value.locked, true);
      expect(value.proof!.anchors, 5);
      expect(value.proof!.residual, lessThan(.15));
    },
  );
  test('native script normalization is retained for Chinese speech', () {
    expect(resourceRecognitionLanguage('zh', 'zh-CN'), 'zh-CN');
    expect(resourceRecognitionLanguage('zh', 'zh-TW'), 'zh-TW');
    expect(resourceRecognitionLanguage('de', null), 'de');
    expect(resourceRecognitionLanguage('en', 'en'), 'en');
    expect(resourceRecognitionLanguage('invalid', null), isNull);
  });
  test(
    'language selection preserves same-media binding while clearing the clock',
    () {
      final value = model();
      hear(value, 0, 0, 0);
      hear(value, 1, 8, 2);
      expect(value.locked, true);
      value.configure('session:source', 'programme', 'ja', null);
      value.install([fixture().resource]);
      expect(value.locked, false);
      hear(value, 0, 20, 0);
      hear(value, 1, 28, 2);
      expect(value.locked, true);
    },
  );
  test(
    'raw movie cues bootstrap independently of any server LOCKED window',
    () {
      final value = model();
      hear(value, 0, 0, 0);
      expect(value.locked, false);
      hear(value, 1, 8, 2);
      expect(value.locked, true);
      expect(value.proof!.offset, closeTo(1200, .001));
      expect(value.proof!.windows, 2);
      // Current video can be far ahead of the speech windows. No catch-up gate.
      expect(value.textAt(30.5), phrases[3]);
    },
  );
  test('old timestamped speech is retained while the raw file is loading', () {
    final value = model(installed: false);
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    expect(value.retainedSpeechWindows, 2);
    expect(value.locked, false);
    value.install([fixture().resource]);
    expect(value.locked, true);
    expect(value.textAt(30.5), phrases[3]);
  });
  test(
    'a growing sample retains a late cue even when its start is unchanged',
    () {
      final value = model();
      value.observe(
        words(0),
        0,
        4,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      expect(value.locked, false);
      value.observe(
        [...words(0), ...words(1, at: 10)],
        0,
        12,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      expect(value.locked, true);
      expect(value.proof!.windows, 1);
      expect(value.proof!.anchors, 2);
      expect(value.textAt(10.5), phrases[1]);
    },
  );
  test('overlapping windows repeating one cue cannot confirm a lock', () {
    final value = model();
    hear(value, 1, 0, 10);
    hear(value, 1, 8, 2);
    expect(value.locked, false);
  });
  test('inconsistent cues in one speech window cannot confirm a lock', () {
    final value = model();
    value.observe(
      [...words(0), ...words(1, at: 8)],
      0,
      12,
      epoch: 1,
      asset: 'asset',
      audioLanguage: 'en',
    );
    expect(value.locked, false);
  });
  test('one speech window can locate two distinct consistent cue onsets', () {
    final value = model();
    value.observe(
      [...words(0), ...words(1, at: 10)],
      0,
      14,
      epoch: 1,
      asset: 'asset',
      audioLanguage: 'en',
    );
    expect(value.locked, true);
    expect(value.proof!.windows, 1);
    expect(value.proof!.anchors, 2);
    expect(value.proof!.rate, 1);
    expect(value.textAt(10.5), phrases[1]);
  });
  test(
    'a later single cue refines a verified offset without dropping text',
    () {
      final value = model();
      value.observe(
        [...words(0), ...words(1, at: 10)],
        0,
        14,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      final before = value.proof!;
      // A new, uniquely matched onset measures a 240 ms correction. Keep the
      // established unit-rate clock and apply a quarter of that correction.
      hear(value, 2, 18, 1.76);
      expect(value.locked, true);
      expect(value.proof!.rate, before.rate);
      expect(value.proof!.offset, closeTo(before.offset + .06, .000001));
      expect(value.textAt(20.5), phrases[2]);
      // Re-decoding the same cue cannot repeatedly nudge the clock.
      final corrected = value.proof!;
      hear(value, 2, 19, .76);
      expect(value.proof, same(corrected));
    },
  );
  test('silent, unmatched and uncertain windows preserve verified onsets', () {
    final value = model();
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    final verified = value.proof!;
    for (var i = 0; i < 20; i++) {
      final start = 50.0 + i * 60;
      value.observe(
        i.isEven
            ? []
            : [
                {
                  'word': 'unmatched synthetic dialogue',
                  'start': 0.0,
                  'probability': .99,
                },
              ],
        start,
        start + 12,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      hear(value, 2, start + 20, 0, confidence: .2);
      expect(value.proof, same(verified));
    }
    expect(value.textAt(20.5), phrases[2]);
  });
  test('one imprecise onset neither clears nor shifts a verified clock', () {
    final resource = fixture(
      edit: (body) {
        final cues = (body['tracks'] as List).single['cues'] as List;
        for (var i = 0; i < cues.length; i++) {
          cues[i]['start'] = 1200.0 + i * 2;
          cues[i]['end'] = 1200.8 + i * 2;
        }
      },
    ).resource;
    final value = model(resource: resource);
    hear(value, 0, 0, 0);
    hear(value, 1, 1, 1);
    final verified = value.proof!;
    // Outside the fitting tolerance but short of contradictory scene timing.
    hear(value, 2, 3, .4);
    expect(value.proof, same(verified));
    expect(value.textAt(4.5), phrases[2]);
    hear(value, 3, 5, 1);
    expect(value.locked, true);
    expect(value.textAt(6.5), phrases[3]);
  });
  test('a verified clock has no maximum gap between reliable dialogue', () {
    final resource = fixture(
      edit: (body) {
        final cues = (body['tracks'] as List).single['cues'] as List;
        cues[2]['start'] = 1800.0;
        cues[2]['end'] = 1804.0;
        cues[3]['start'] = 1810.0;
        cues[3]['end'] = 1814.0;
      },
    ).resource;
    final value = model(resource: resource);
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    value.observe([], 300, 312, epoch: 1, asset: 'asset', audioLanguage: 'en');
    hear(value, 2, 598, 2);
    expect(value.locked, true);
    expect(value.textAt(600.5), phrases[2]);
    expect(value.proof!.offset, closeTo(1200, .000001));
  });
  test('low confidence, wrong language and repeated cue text never lock', () {
    for (final low in [true, false]) {
      final value = model();
      hear(
        value,
        0,
        0,
        0,
        language: low ? 'en' : 'ja',
        confidence: low ? 0.2 : 0.99,
      );
      hear(
        value,
        1,
        8,
        2,
        language: low ? 'en' : 'ja',
        confidence: low ? 0.2 : 0.99,
      );
      expect(value.locked, false);
    }
    final value = model(resource: fixture(repeated: true).resource);
    hear(value, 0, 0, 0);
    hear(value, 0, 8, 2);
    expect(value.locked, false);
  });
  test(
    'dropping a low-confidence intervening word cannot create an anchor',
    () {
      final value = model();
      final corrupted = words(0)
        ..insert(2, {
          'word': 'unrelated',
          'start': .5,
          'end': .7,
          'probability': .1,
        });
      value.observe(
        corrupted,
        0,
        12,
        epoch: 1,
        asset: 'asset',
        audioLanguage: 'en',
      );
      hear(value, 1, 8, 2);
      expect(value.locked, false);
    },
  );
  test('new programme, language and pin clear the old clock and speech', () {
    final value = model();
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    expect(value.locked, true);
    value.configure('session:source', 'other', 'en', null);
    expect(value.textAt(10), '');
    expect(value.retainedSpeechWindows, 0);
    value.configure('session:source', 'programme', 'ja', null);
    expect(value.locked, false);
    value.configure('session:source', 'programme', 'en', 'd' * 64);
    value.install([fixture().resource]);
    expect(value.hasResources, false);
  });
  test(
    'ad and asset/epoch boundaries clear clocks before further captions',
    () {
      final value = model();
      hear(value, 0, 0, 0);
      hear(value, 1, 8, 2);
      value.setPlayback(2, 'ad', ad: true);
      expect(value.textAt(10.5), '');
      hear(value, 0, 0, 0, epoch: 1);
      expect(value.locked, false);
      value.setPlayback(3, 'returned', ad: false);
      hear(value, 1, 8, 2, epoch: 1);
      expect(value.locked, false);
      hear(value, 0, 0, 0, epoch: 3, asset: 'returned');
      hear(value, 1, 8, 2, epoch: 3, asset: 'returned');
      expect(value.locked, true);
    },
  );
  test('conflicting independent timing cannot keep an old clock', () {
    final value = model();
    hear(value, 0, 0, 0);
    hear(value, 1, 8, 2);
    expect(value.locked, true);
    hear(value, 2, 30, 2);
    expect(value.locked, false);
    expect(value.textAt(30.5), '');
  });
  test(
    'three independent windows can validate a small clock-rate difference',
    () {
      final value = model(resource: fixture(rate: 1.02).resource);
      hear(value, 0, 0, 0);
      hear(value, 1, 8, 2);
      hear(value, 2, 18, 2);
      expect(value.locked, true);
      expect(value.proof!.rate, closeTo(1.02, .001));
      expect(value.proof!.residual, lessThan(.01));
    },
  );
  test(
    'no permission, wrong digest, extra secret fields and stale scope reject',
    () {
      final f = fixture();
      expect(
        () => DownloadedSubtitleResource.decode(f.raw, f.descriptor, 'other'),
        throwsFormatException,
      );
      final changed = Uint8List.fromList(f.raw)..[0] = 0;
      expect(
        () => DownloadedSubtitleResource.decode(
          changed,
          f.descriptor,
          'programme',
        ),
        throwsFormatException,
      );
      expect(
        () => fixture(edit: (data) => data['sessionToken'] = 'not allowed'),
        throwsFormatException,
      );
      expect(
        () => SubtitleResourceDescriptor.parse({
          'identityVerified': true,
          'deliveryAllowed': false,
        }),
        throwsFormatException,
      );
    },
  );
  test(
    'memory and disk reuse revalidate fresh descriptors and do not redownload',
    () async {
      final directory = await Directory.systemTemp.createTemp(
        'bobtv-resource-cache-test-',
      );
      addTearDown(() => directory.delete(recursive: true));
      final f = fixture();
      var requests = 0;
      Future<Uint8List> fetch() async {
        requests++;
        return f.raw;
      }

      final cache = LocalSubtitleResourceCache(
        directory: () async => directory,
      );
      await cache.load(f.descriptor, 'programme', fetch);
      await cache.load(f.descriptor, 'programme', fetch);
      expect(requests, 1);
      expect(cache.memoryHits, 1);
      final reopened = LocalSubtitleResourceCache(
        directory: () async => directory,
      );
      await reopened.load(f.descriptor, 'programme', fetch);
      expect(requests, 1);
      expect(reopened.diskHits, 1);
      expect(
        await File('${directory.path}/${f.descriptor.version}.json').exists(),
        true,
      );
      expect(
        () => reopened.load(f.descriptor, 'other', fetch),
        throwsFormatException,
      );
    },
  );
}
