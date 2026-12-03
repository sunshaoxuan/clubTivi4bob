import 'dart:typed_data';

import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/features/player/playback_stall_detector.dart';
import 'package:clubtivi/features/player/player_service.dart';
import 'package:drift/native.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('recognizes a long-running identical frame', () {
    final pixels = Uint8List.fromList([
      for (var i = 0; i < 64 * 36; i++) ...[20, 40, 80, 255],
    ]);
    final first = PlayerService.frameFingerprint(pixels, 64, 36);
    final second = PlayerService.frameFingerprint(pixels, 64, 36);
    expect(PlayerService.framesAreNearlyIdentical(first, second), isTrue);
  });

  for (final changingDigits in [true, false]) {
    test('low-motion frames with advancing playback stay healthy ($changingDigits)', () {
      final detector = PlaybackStallDetector();
      final visual = LowMotionFrameSequence();
      List<int>? previous;
      for (var sample = 0; sample < 12; sample++) {
        final pixels = Uint8List.fromList([
          for (var i = 0; i < 64 * 36; i++) ...[
            if (changingDigits && i % 64 < 8 && i ~/ 64 < 5)
              (sample.isEven ? 10 : 200)
            else
              20,
            40, 80, 255,
          ],
        ]);
        final frame = PlayerService.frameFingerprint(pixels, 64, 36);
        if (previous != null) {
          expect(PlayerService.framesAreNearlyIdentical(previous, frame), isTrue);
          if (changingDigits) expect(frame, isNot(equals(previous)));
        }
        previous = frame;
        expect(visual.add(frame), sample == 3);
        final state = detector.add(PlaybackHealthSample(
          position: Duration(seconds: 15 * sample),
          cacheSeconds: null,
          buffering: false,
          playing: true,
        ));
        expect(state.healthy, isTrue);
        expect(state.shouldFailover, isFalse);
      }
      for (var i = 0; i < 10; i++) {
        final state = detector.add(const PlaybackHealthSample(
          position: Duration(seconds: 165),
          cacheSeconds: null,
          buffering: false,
          playing: true,
        ));
        if (i == 9) expect(state.shouldFailover, isTrue);
      }
    });
  }

  test('visual reason cannot block or enqueue deletion; confirmed manual reason can', () async {
    final database = db.AppDatabase.forTesting(NativeDatabase.memory());
    addTearDown(database.close);
    const url = 'https://example.invalid/countdown.m3u8';
    await database.upsertProvider(db.ProvidersCompanion.insert(
      id: 'bobtv-reviewed', name: 'Fixture', type: 'm3u',
    ));
    await database.upsertChannels([
      db.ChannelsCompanion.insert(id: 'countdown', providerId: 'bobtv-reviewed',
          name: 'Countdown', streamUrl: url),
    ]);
    final initial = await database.pendingSharedEvents();
    expect(await database.blockAndDeleteStreamUrl(url, reason: 'static_advertising_frame'), 0);
    expect(await database.isStreamUrlBlocked(url), isFalse);
    expect(await database.pendingSharedEvents(), equals(initial));
    expect(await database.blockAndDeleteStreamUrl(url, reason: 'user_reported_wrong_content'), 1);
    expect(await database.isStreamUrlBlocked(url), isTrue);
    final events = await database.pendingSharedEvents();
    expect(events.singleWhere((event) => event['kind'] == 'retire')['payload'],
        {'reason': 'user_reported_wrong_content'});
    expect((events.singleWhere((event) => event['kind'] == 'delete')['payload'] as Map)['reason'],
        'channel_row_deleted');
  });

  test('keeps moving television frames out of static detection', () {
    final firstPixels = Uint8List.fromList([
      for (var i = 0; i < 64 * 36; i++) ...[10, 20, 30, 255],
    ]);
    final secondPixels = Uint8List.fromList([
      for (var i = 0; i < 64 * 36; i++) ...[
        i % 255,
        (i * 3) % 255,
        (i * 7) % 255,
        255,
      ],
    ]);
    final first = PlayerService.frameFingerprint(firstPixels, 64, 36);
    final second = PlayerService.frameFingerprint(secondPixels, 64, 36);
    expect(PlayerService.framesAreNearlyIdentical(first, second), isFalse);
  });
}
