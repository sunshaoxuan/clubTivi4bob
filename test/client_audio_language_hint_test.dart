import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/features/player/client_audio_language_hint.dart';

void main() {
  const owner = (1, 'audio-track', 'multilingual-model');
  void clear(
    EnglishAudioEvidence policy,
    double start,
    double end, {
    Object key = owner,
    String? language = 'en',
    int words = 12,
    double span = 6,
    bool automatic = true,
  }) => policy.record(
    key,
    automatic: automatic,
    detectedLanguage: language,
    reliableWords: words,
    reliableSpan: span,
    start: start,
    end: end,
  );
  EnglishAudioEvidence seeded() {
    final p = EnglishAudioEvidence();
    expect(p.takeHint(owner, 0, 12), isNull);
    clear(p, 0, 12);
    expect(p.takeHint(owner, 4, 20), isNull);
    clear(p, 4, 20);
    return p;
  }

  test('unknown audio is automatic; two clear results permit a hint', () {
    expect(seeded().takeHint(owner, 12, 28), 'en');
  });
  test('hinted calls never renew themselves; third call is automatic', () {
    final p = seeded();
    for (final start in [12.0, 20.0]) {
      expect(p.takeHint(owner, start, start + 16), 'en');
      clear(p, start, start + 16, automatic: false);
    }
    expect(p.takeHint(owner, 28, 44), isNull);
    clear(p, 28, 44);
    expect(p.takeHint(owner, 36, 52), 'en');
  });
  test(
    'only two reused calls are allowed without another automatic result',
    () {
      final p = seeded();
      expect(p.takeHint(owner, 12, 28), 'en');
      expect(p.takeHint(owner, 20, 36), 'en');
      expect(p.takeHint(owner, 28, 44), isNull);
      expect(p.takeHint(owner, 32, 48), isNull);
    },
  );
  test('effects, weak words and short bursts never authorize reuse', () {
    for (final value in [(7, 6.0), (12, 2.0), (0, 0.0)]) {
      final p = EnglishAudioEvidence();
      p.takeHint(owner, 0, 12);
      clear(p, 0, 12, words: value.$1, span: value.$2);
      p.takeHint(owner, 4, 20);
      clear(p, 4, 20, words: value.$1, span: value.$2);
      expect(p.takeHint(owner, 12, 28), isNull);
    }
  });
  test('non English detection never becomes an English hint', () {
    final p = EnglishAudioEvidence();
    p.takeHint(owner, 0, 12);
    clear(p, 0, 12, language: 'ja');
    p.takeHint(owner, 4, 20);
    clear(p, 4, 20, language: 'ja');
    expect(p.takeHint(owner, 12, 28), isNull);
  });
  test('weak hinted recognition immediately requires automatic detection', () {
    final p = seeded();
    p.takeHint(owner, 12, 28);
    clear(p, 12, 28, automatic: false, words: 2);
    expect(p.takeHint(owner, 20, 36), isNull);
  });
  test(
    'epoch, audio track and model changes independently invalidate hints',
    () {
      for (final key in [
        (2, 'audio-track', 'multilingual-model'),
        (1, 'other-track', 'multilingual-model'),
        (1, 'audio-track', 'other-model'),
      ]) {
        expect(seeded().takeHint(key, 12, 28), isNull);
      }
    },
  );
  test('long source gaps require fresh confirmation', () {
    final p = seeded();
    expect(p.takeHint(owner, 60, 76), isNull);
    clear(p, 60, 76);
    expect(p.takeHint(owner, 68, 84), isNull);
  });
  test('old results and replay cannot supply a second confirmation', () {
    final p = EnglishAudioEvidence();
    p.takeHint(owner, 0, 12);
    clear(p, 0, 12);
    p.takeHint(owner, 0, 12);
    clear(p, 0, 12);
    expect(p.takeHint(owner, 4, 20), isNull);
    clear(p, 4, 20);
    clear(p, 0, 12);
    expect(p.takeHint(owner, 12, 28), 'en');
  });
  test('old owner cannot authorize a replacement session', () {
    final p = seeded();
    const next = (2, 'audio-track', 'multilingual-model');
    p.takeHint(next, 12, 28);
    clear(p, 12, 28, key: owner);
    expect(p.takeHint(next, 20, 36), isNull);
  });
  test('reset does not retain prior evidence', () {
    final p = seeded()..reset();
    expect(p.takeHint(owner, 12, 28), isNull);
  });
  test('invalid timestamps cannot authorize reuse', () {
    for (final pair in [
      (double.nan, 28.0),
      (12.0, double.infinity),
      (12.0, 12.0),
    ]) {
      expect(seeded().takeHint(owner, pair.$1, pair.$2), isNull);
    }
  });
  test('a claimed span outside the captured window cannot confirm English', () {
    final p = EnglishAudioEvidence();
    p.takeHint(owner, 0, 12);
    clear(p, 0, 12, span: 100);
    p.takeHint(owner, 4, 20);
    clear(p, 4, 20, span: 100);
    expect(p.takeHint(owner, 12, 28), isNull);
  });
  test('raw explicit metadata excludes unsupported subtitle-language tags', () {
    for (final tag in [
      'zh',
      'zho',
      'de',
      'deu',
      'en',
      'eng',
      'mul',
      'zxx',
      'und-Latn',
    ]) {
      final p = seeded();
      expect(EnglishAudioEvidence.metadataUnspecified(tag), isFalse);
      expect(p.takeHint(owner, 12, 28, streamLanguage: tag), isNull);
      expect(p.takeHint(owner, 20, 36), isNull);
    }
  });
  test(
    'only absent and explicit unknown tags allow automatic evidence reuse',
    () {
      for (final tag in [null, '', ' ', 'und', 'UNKNOWN', 'auto']) {
        expect(EnglishAudioEvidence.metadataUnspecified(tag), isTrue);
        expect(seeded().takeHint(owner, 12, 28, streamLanguage: tag), 'en');
      }
    },
  );
}
