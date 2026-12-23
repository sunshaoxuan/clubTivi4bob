import 'dart:typed_data';
import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/features/player/client_audio_window.dart';

Uint8List samples(int count, int value) =>
    Int16List.fromList(List.filled(count, value)).buffer.asUint8List();

void main() {
  test('slow recognition reduces repeated work without skipping new PCM', () {
    final budget = SpeechPlaybackBudget();
    budget.record(16, 8);
    expect(budget.overlapSeconds(16), 8);
    budget.record(16, 24.6);
    expect(budget.overlapSeconds(16), 2);
    final queue = ContinuousPcmWindows();
    final chunks = [(start: 0.0, bytes: samples(64 * 16000, 1))];
    final first = queue.take(
      chunks,
      minimumSeconds: 12,
      minimumNewSeconds: 4,
      overlapSeconds: 8,
    )!;
    // Initial latest window choice is unchanged. Real capture starts at zero.
    expect(first.window.end, 64);
    queue.reset();
    var previous = queue
        .take(
          [(start: 0.0, bytes: samples(16 * 16000, 1))],
          minimumSeconds: 12,
          minimumNewSeconds: 4,
        )!
        .window;
    for (var i = 0; i < 3; i++) {
      final next = queue.take(
        chunks,
        minimumSeconds: 12,
        minimumNewSeconds: 4,
        overlapSeconds: budget.overlapSeconds(16),
      )!;
      expect(next.window.start, previous.end - 2);
      expect(next.droppedSeconds, 0);
      expect(next.window.end, greaterThan(previous.end));
      previous = next.window;
    }
    expect(previous.end, 58);
    budget.record(16, 4);
    budget.record(16, 4);
    budget.record(16, 4);
    expect(budget.overlapSeconds(16), 8);
  });

  test(
    'short English clues keep audio times and skip low confidence or noise',
    () {
      Map<String, dynamic> word(String text, double confidence, int time) => {
        'word': text,
        'probability': confidence,
        'start': time,
        'end': time + .2,
      };
      final keyword = word(' lighthouse,', .96, 7);
      final words = [
        word('[MUSIC]', .99, 0),
        word('please', .71, 2),
        word('unreliable', .4, 4),
        keyword,
      ];
      List<dynamic> observe(List<dynamic> input, String? language) =>
          alignmentObservation(input, reliableDialogueWords(input), language);
      expect(observe(words, 'en'), [keyword]);
      expect(observe(words, 'fr'), isEmpty);
      expect(observe(words, null), isEmpty);
      expect(observe([word('ok', .99, 1)], 'en'), isEmpty);
      final phrase = [word('we', .82, 1), word('found', .85, 2), keyword];
      expect(observe(phrase, 'en'), phrase);
      final full = [...phrase, word('again', .7, 9)];
      expect(observe(full, 'en'), same(full));
    },
  );

  test(
    'only credible timestamped dialogue enables a text alignment attempt',
    () {
      expect(reliableDialogueWords([]), isEmpty);
      expect(
        reliableDialogueWords([
          {'word': '[MUSIC]', 'start': 0, 'end': 1, 'probability': .99},
          {'word': '(explosion)', 'start': 1, 'end': 2, 'probability': .99},
          {'word': 'guess', 'start': 2, 'end': 3, 'probability': .4},
          {'word': 'bad clock', 'start': 4, 'end': 3, 'probability': .9},
          {'word': '123', 'start': 4, 'end': 5, 'probability': .9},
        ]),
        isEmpty,
      );
      final words = [
        {'word': 'where', 'start': .5, 'end': .8, 'probability': .8},
        {'word': 'unclear', 'start': 1, 'end': 2, 'probability': .2},
        {'word': 'going', 'start': 3.1, 'end': 3.5, 'probability': .9},
        {'word': '帰ろう', 'start': 7, 'end': 7.7, 'probability': .85},
        {'word': '现在', 'start': 10, 'end': 10.4, 'probability': .95},
      ];
      final result = reliableDialogueWords(words);
      expect(result.map((w) => w['word']), ['where', 'going', '帰ろう', '现在']);
      expect(result.last['start'], 10);
      expect(words.length, 5);
    },
  );

  test('busy ASR consumes pending dialogue in order after long effects', () {
    final queue = ContinuousPcmWindows();
    final chunks = <PcmChunk>[];
    void capture(int begin, int end) {
      for (var second = begin; second < end; second++) {
        // Distinct sample values mark the brief speech at 34 to 38 seconds.
        chunks.add((start: second.toDouble(), bytes: samples(16000, second)));
        retainPcmContext(
          chunks,
          second + 1.0,
          mobile: false,
          historySeconds: 64,
        );
      }
    }

    capture(0, 12);
    expect(
      queue.take(chunks, minimumSeconds: 12, minimumNewSeconds: 4)!.window.end,
      12,
    );
    // The initial effects-only recognition occupies the worker for 40 seconds.
    capture(12, 52);
    final windows = <PcmWindow>[];
    while (true) {
      final next = queue.take(chunks, minimumSeconds: 12, minimumNewSeconds: 4);
      if (next == null) break;
      expect(next.droppedSeconds, 0);
      windows.add(next.window);
    }
    expect(windows.first.start, 4);
    expect(windows.last.end, 52);
    final speech = windows.firstWhere((w) => w.start <= 34 && w.end >= 38);
    final pcm = speech.bytes.buffer.asInt16List();
    expect(pcm[((34 - speech.start) * 16000).round()], 34);
    expect(pcm[((37 - speech.start) * 16000).round()], 37);
    for (var i = 1; i < windows.length; i++) {
      expect(windows[i].start, lessThan(windows[i - 1].end));
      expect(windows[i].end, greaterThan(windows[i - 1].end));
    }
  });

  test(
    'bounded overload reports dropped history without moving timestamps',
    () {
      final queue = ContinuousPcmWindows();
      final chunks = [(start: 0.0, bytes: samples(12 * 16000, 1))];
      queue.take(chunks, minimumSeconds: 12, minimumNewSeconds: 4);
      chunks.clear();
      for (var second = 12; second < 180; second++) {
        chunks.add((start: second.toDouble(), bytes: samples(16000, second)));
        retainPcmContext(
          chunks,
          second + 1.0,
          mobile: true,
          historySeconds: 64,
        );
      }
      expect(
        chunks.fold<int>(0, (sum, c) => sum + c.bytes.length),
        lessThanOrEqualTo(65 * 32000),
      );
      final next = queue.take(
        chunks,
        minimumSeconds: 12,
        minimumNewSeconds: 4,
      )!;
      expect(next.droppedSeconds, greaterThan(0));
      expect(next.window.start, chunks.first.start);
      expect(next.window.duration, 16);
    },
  );

  test(
    'an expired match can catch up to recent dialogue on its original clock',
    () {
      final queue = ContinuousPcmWindows();
      final old = (start: 0.0, bytes: samples(16 * 16000, 1));
      queue.take([old], minimumSeconds: 12, minimumNewSeconds: 4);
      final recent = (start: 16.0, bytes: samples(24 * 16000, 2));
      final catchUp = queue.take(
        [old, recent],
        minimumSeconds: 8,
        minimumNewSeconds: 4,
        followLive: true,
        maximumSeconds: 12,
      )!;
      expect(catchUp.window.start, 28);
      expect(catchUp.window.end, 40);
      expect(catchUp.window.bytes.buffer.asInt16List(), everyElement(2));
      expect(
        queue.take([old, recent], minimumSeconds: 8, minimumNewSeconds: 4),
        isNull,
      );
    },
  );

  test('ad or programme reset discards old windows and uses the new clock', () {
    final queue = ContinuousPcmWindows();
    queue.take(
      [(start: 100.0, bytes: samples(16 * 16000, 1))],
      minimumSeconds: 6,
      minimumNewSeconds: 2,
    );
    queue.reset();
    final next = queue.take(
      [(start: 0.0, bytes: samples(6 * 16000, 2))],
      minimumSeconds: 6,
      minimumNewSeconds: 2,
    )!;
    expect(next.window.start, 0);
    expect(next.window.end, 6);
    expect(next.window.bytes.buffer.asInt16List(), everyElement(2));
  });

  test('capture gap cannot strand the pending recognition cursor', () {
    final queue = ContinuousPcmWindows();
    queue.take(
      [(start: 0.0, bytes: samples(12 * 16000, 1))],
      minimumSeconds: 12,
      minimumNewSeconds: 4,
    );
    final next = queue.take(
      [
        (start: 0.0, bytes: samples(12 * 16000, 1)),
        (start: 40.0, bytes: samples(16 * 16000, 2)),
      ],
      minimumSeconds: 12,
      minimumNewSeconds: 4,
    )!;
    expect(next.window.start, 40);
    expect(next.window.end, 56);
    expect(next.droppedSeconds, 36);
    expect(
      queue.take(
        [
          (start: 0.0, bytes: samples(12 * 16000, 1)),
          (start: 40.0, bytes: samples(16 * 16000, 2)),
        ],
        minimumSeconds: 12,
        minimumNewSeconds: 4,
      ),
      isNull,
    );
  });

  test(
    'locked checks follow live audio without replaying the whole backlog',
    () {
      final queue = ContinuousPcmWindows();
      final next = queue.take(
        [(start: 0.0, bytes: samples(64 * 16000, 1))],
        minimumSeconds: 12,
        minimumNewSeconds: 4,
        followLive: true,
      )!;
      expect(next.window.start, 48);
      expect(next.window.end, 64);
    },
  );

  test(
    'recognition input safely amplifies quiet PCM without moving samples',
    () {
      final quiet = Uint8List(16);
      final data = ByteData.sublistView(quiet);
      data.setInt16(0, 200, Endian.little);
      data.setInt16(4, -200, Endian.little);
      final adjusted = prepareRecognitionPcm(quiet);
      expect(adjusted.gain, 3);
      expect(adjusted.bytes.length, quiet.length);
      expect(data.getInt16(0, Endian.little), 200);
      final result = ByteData.sublistView(adjusted.bytes);
      expect(result.getInt16(0, Endian.little), 600);
      expect(result.getInt16(2, Endian.little), 0);
      expect(result.getInt16(4, Endian.little), -600);
      expect(prepareRecognitionPcm(Uint8List(16)).gain, 1);
      data.setInt16(6, 25000, Endian.little);
      expect(prepareRecognitionPcm(quiet).gain, 1);
    },
  );

  test('early recovery attempts retain the first cue for a longer phrase', () {
    final chunks = <PcmChunk>[];
    for (var second = 0; second < 32; second++) {
      chunks.add((start: 100.0 + second, bytes: samples(16000, second + 1)));
      retainPcmContext(chunks, 101.0 + second, mobile: false);
      if (second == 5) {
        expect(buildPcmWindow(chunks)!.duration, 6);
      }
    }
    final window = buildPcmWindow(chunks)!;
    expect(window.start, 100);
    expect(window.end, 132);
    final pcm = window.bytes.buffer.asInt16List();
    expect(pcm.first, 1);
    expect(pcm[18 * 16000], 19);
    expect(pcm.last, 32);
  });

  test('mobile recovery retains a sentence with bounded PCM history', () {
    final chunks = <PcmChunk>[];
    for (var second = 0; second < 120; second++) {
      chunks.add((start: second.toDouble(), bytes: samples(16000, second)));
      retainPcmContext(chunks, second + 1.0, mobile: true);
    }
    final window = buildPcmWindow(chunks)!;
    expect(window.duration, lessThanOrEqualTo(17));
    expect(window.duration, greaterThanOrEqualTo(16));
    expect(window.end, 120);
    expect(window.bytes.buffer.asInt16List().last, 119);
  });

  test('missed capture time stays silent without shifting later dialogue', () {
    final window = buildPcmWindow([
      (start: 10.0, bytes: samples(160, 123)),
      (start: 10.03, bytes: samples(160, 456)),
    ])!;
    final pcm = window.bytes.buffer.asInt16List();
    expect(window.end, closeTo(10.04, 1e-9));
    expect(window.gapSeconds, closeTo(.02, 1e-9));
    expect(pcm.take(160), everyElement(123));
    expect(pcm.skip(160).take(320), everyElement(0));
    expect(pcm.skip(480), everyElement(456));
  });

  test('overlapping taps do not duplicate already captured samples', () {
    final window = buildPcmWindow([
      (start: 20.0, bytes: samples(320, 123)),
      (start: 20.01, bytes: samples(320, 456)),
    ])!;
    expect(window.duration, closeTo(.03, 1e-9));
    expect(window.gapSeconds, 0);
    final pcm = window.bytes.buffer.asInt16List();
    expect(pcm.take(320), everyElement(123));
    expect(pcm.skip(320), everyElement(456));
  });

  test('unusable and unbounded native clocks are rejected', () {
    expect(buildPcmWindow([]), isNull);
    expect(
      () => buildPcmWindow([(start: double.nan, bytes: samples(1, 0))]),
      throwsFormatException,
    );
    expect(
      () => buildPcmWindow([
        (start: 0.0, bytes: samples(1, 0)),
        (start: 41.0, bytes: samples(1, 0)),
      ]),
      throwsFormatException,
    );
  });

  test('recognition slower than real time raises the playback reserve', () {
    final budget = SpeechPlaybackBudget();
    expect(budget.minimumSeconds(16, cold: true), 24);
    budget.record(16, 23.4);
    expect(budget.minimumSeconds(16, cold: false), 30);
    expect(budget.minimumSeconds(8, cold: false), closeTo(16.625, .001));
  });

  test(
    'short recovery windows and faster devices lower the measured reserve',
    () {
      final budget = SpeechPlaybackBudget()..record(16, 24);
      for (var i = 0; i < 3; i++) {
        budget.record(16, 4);
      }
      expect(budget.minimumSeconds(16, cold: false), 8);
      budget.record(double.nan, 100);
      budget.record(0, 100);
      expect(budget.minimumSeconds(8, cold: false), 8);
    },
  );

  test(
    'a music stall cannot monopolize a fast recovery worker for 40 seconds',
    () {
      final budget = SpeechPlaybackBudget()..record(32, 14);
      expect(budget.recoveryTimeoutSeconds(12), 15);
      budget.record(16, 24);
      expect(budget.recoveryTimeoutSeconds(8), 23);
      expect(budget.recoveryTimeoutSeconds(32), 40);
    },
  );
}
