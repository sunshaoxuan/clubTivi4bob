import 'dart:convert';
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
    'referenceVersion': reference,
    'sourceLanguage': 'en',
    'bytes': raw.length,
    'variantIds': [variant],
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
  test('overlapping windows repeating one cue cannot confirm a lock', () {
    final value = model();
    hear(value, 1, 0, 10);
    hear(value, 1, 8, 2);
    expect(value.locked, false);
  });
  test('multiple cues in only one speech window cannot confirm a lock', () {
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
