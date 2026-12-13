import 'package:clubtivi/features/channels/startup_live_board.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test(
    'carousel preserves rank order, skips stalled previews and keeps its current card',
    () {
      const ranked = ['film', 'news', 'sport'];
      expect(nextReadyLivePreview(ranked, 'film', {'film', 'sport'}), 'sport');
      expect(nextReadyLivePreview(ranked, 'sport', {'news', 'sport'}), 'news');
      expect(nextReadyLivePreview(ranked, 'sport', {'sport'}), isNull);
    },
  );

  test(
    'a preview needs decoded picture, audio, forward time and buffered media',
    () {
      bool ready({
        bool firstFrame = true,
        bool playing = true,
        bool buffering = false,
        bool hasAudio = true,
        int stableMs = 800,
        bool advancing = true,
        double bufferedSeconds = 2,
      }) => livePreviewIsReady(
        firstFrame: firstFrame,
        playing: playing,
        buffering: buffering,
        hasAudio: hasAudio,
        stableFor: Duration(milliseconds: stableMs),
        advancing: advancing,
        bufferedSeconds: bufferedSeconds,
      );

      expect(ready(), isTrue);
      expect(ready(firstFrame: false), isFalse);
      expect(ready(playing: false), isFalse);
      expect(ready(buffering: true), isFalse);
      expect(ready(hasAudio: false), isFalse);
      expect(ready(stableMs: 749), isFalse);
      expect(ready(advancing: false), isFalse);
      expect(ready(bufferedSeconds: 1.49), isFalse);
    },
  );
}
