# Continuous dialogue capture, 2026-12-05

The client previously retained only 16 seconds of mobile PCM or 32 seconds of desktop PCM and resampled the latest buffer after recognition completed. A busy recognizer could outlive that history. Its restart also cleared capture history. These are code-level failure paths, not proof of the current live stream's failure cause.

The shared client now retains up to 64 seconds of pending PCM (plus at most one native chunk) and consumes windows in capture order. Each recognition window is at most 16 seconds with eight seconds of overlap. While unlocked, another window can run when it contains at least four new seconds (two during reacquisition). Decoder capture continues while recognition is busy or its worker is restarting. Restart preserves the capture cursor and pending samples. Confirmed programme, audio and advert boundaries reset pending context. Disabled captions, absent player clock and expired programme context retain their existing safeguards.

When discovery has no usable candidate, capture continues; recognition checks retain the existing 30-second cadence. Locked verification also follows live audio at the existing cadence. Mobile processing still uses the measured playback reserve, calculated for the actual maximum 16-second recognition window. There is one recognition worker, not an unbounded task queue. Audio remains local. Sustained overload can exceed bounded history; the client records the dropped duration instead of pretending capture was complete.

Text alignment requires at least four credible timestamped words. Empty results, low-confidence words and bracketed effects annotations alone do not initiate text matching. Credible words can be separated in time, and matching retains the original full recognition result and its timing for the server's existing confidence scoring. This is a recognition-result gate, not a new acoustic voice-activity detector; music hallucinations cannot be excluded by this gate alone. Clock-only observations and programme/resource polling continue separately.

Diagnostics add `reliableWords`, `pendingAudioSeconds` and `client_asr_window_overrun.droppedSeconds`, without audio payloads. Regression cases cover a 40-second occupied recognizer with short dialogue arriving at seconds 34 to 38, bounded overload, gaps, overlapping samples, programme/advert resets, multilingual credible words and live verification.

Verification used existing cached dependencies (`flutter pub get --offline`). The final targeted command passed 23 tests:

```sh
flutter test --no-pub test/client_audio_window_test.dart test/offline_asr_policy_test.dart test/subtitle_media_recovery_test.dart
dart analyze lib/features/player/client_audio_window.dart lib/features/player/client_audio_subtitles.dart test/client_audio_window_test.dart
```

Both commands exited 0 and analysis reported no issues. Earlier broader local regression also passed the HLS clock, subtitle session and manual variant tests. These tests use generated PCM and local fixtures, without real movie dialogue or a live playback timing measurement.

This change is not a published client release. Windows live on-screen captions, signed subtitle error measurements, and the previously observed `ad=true` state require separate live acceptance. This patch does not reclassify unknown HLS programme segments as a verified movie or bypass advert suspension.
