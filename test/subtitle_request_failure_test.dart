import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/features/player/subtitle_request_failure.dart';
import 'package:clubtivi/features/player/subtitle_status.dart';
import 'package:clubtivi/features/player/client_audio_subtitles.dart' as audio;
void main() {
 test('client startup path compiles with typed failures', () {expect(audio.ClientAudioSubtitles, isNotNull);});
 for(final code in ['unsupported_or_stale_programme','current_programme_required']) {
  test('programme 404 stays a guide failure: $code', () {
   expect(SubtitleRequestFailure(404,code).phase,SubtitlePhase.programmeUnavailable);
  });
 }
 for(final status in [401,403,500,503]) {
  test('actual service failures stay unavailable: $status', () {
   expect(SubtitleRequestFailure(status,'unsupported_or_stale_programme').phase,SubtitlePhase.serviceUnavailable);
  });
 }
 test('unknown or HTML 404 remains a service failure', () {
  expect(const SubtitleRequestFailure(404,null).phase,SubtitlePhase.serviceUnavailable);
  expect(const SubtitleRequestFailure(404,'expired_session').phase,SubtitlePhase.serviceUnavailable);
 });
}
