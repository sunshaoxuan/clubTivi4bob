import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:clubtivi/data/services/stream_health_tracker.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUp(() => SharedPreferences.setMockInitialValues({}));
  test('real tracker emits bounded attempts and typed failures without raw errors', () {
    final tracker = StreamHealthTracker();
    final events = <Map<String,Object?>>[];
    tracker.onRegionalObservation = (_, event) => events.add(event);
    const url = 'https://media.example.org/movie.m3u8';
    tracker.recordAttempt(url);
    tracker.recordAttempt(url);
    tracker.recordManualSkip(url);
    tracker.recordPlaybackFailure(url, StateError('network offline secret=private'));
    tracker.recordPlaybackFailure(url, StateError('403 unavailable'));
    tracker.recordPlaybackFailure(url, StateError('timeout'));
    tracker.recordPlaybackFailure(url, StateError('404 unavailable'));
    tracker.recordPlaybackSuccess(url);
    expect(events.where((e)=>e['observation']=='attempt').length, 1);
    expect(events.where((e)=>e['observation']=='manual'), isEmpty);
    expect(events.where((e)=>e['observation']=='playback_failure').map((e)=>e['failureType']),
           ['network','restricted','timeout','route']);
    expect(events.toString(), isNot(contains('secret')));
    expect(events.last['observation'], 'playback');
  });
}
