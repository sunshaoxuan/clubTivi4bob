import 'dart:async';
import 'package:flutter_test/flutter_test.dart';
import 'package:clubtivi/data/services/playback_failure.dart';

void main() {
  for(final message in ['HTTP 404 private-url-token', 'decoder failed private-url-token']) {
    test('late native error after open completes is classified once $message', () async {
      final nativeErrors=StreamController<String>.broadcast();
      final reports=<PlaybackFailureType>[];
      final observer=PreviewFailureObserver(nativeErrors.stream,isCurrent:()=>true,report:reports.add);
      await Future<void>.value(); // Native open completed, errors arrive independently.
      nativeErrors.add('unknown native warning');
      nativeErrors.add(message);
      await Future<void>.delayed(Duration.zero);
      await observer.finish(promoted:false);
      await observer.finish(promoted:false);
      expect(reports,[PlaybackFailureType.route]);
      expect(reports.toString(),isNot(contains('private')));
      expect(nativeErrors.hasListener,isFalse);
      await nativeErrors.close();
    });
  }
  test('ordinary timeout stays timeout and selection changes suppress reporting', () async {
    final errors=StreamController<String>.broadcast();
    var current=true;
    final reports=<PlaybackFailureType>[];
    final first=PreviewFailureObserver(errors.stream,isCurrent:()=>current,report:reports.add);
    await first.finish(promoted:false);
    expect(reports,[PlaybackFailureType.timeout]);
    final second=PreviewFailureObserver(errors.stream,isCurrent:()=>current,report:reports.add);
    current=false;
    errors.add('HTTP 404');
    await second.finish(promoted:false);
    expect(reports,[PlaybackFailureType.timeout]);
    expect(errors.hasListener,isFalse);
    await errors.close();
  });
  test('promotion cancels listener and late dispose error cannot create a report', () async {
    final errors=StreamController<String>.broadcast();
    final reports=<PlaybackFailureType>[];
    final observer=PreviewFailureObserver(errors.stream,isCurrent:()=>true,report:reports.add);
    errors.add('HTTP 404');
    await Future<void>.delayed(Duration.zero);
    await observer.finish(promoted:true);
    expect(errors.hasListener,isFalse);
    errors.add('decode disposal error');
    observer.observe(StateError('decode disposal error'));
    await observer.finish(promoted:false);
    expect(reports,isEmpty);
    await errors.close();
  });
  test('disposal after asynchronous error cancels without reporting a failed old selection', () async {
    final errors=StreamController<String>.broadcast();
    var disposed=false;
    final reports=<PlaybackFailureType>[];
    final observer=PreviewFailureObserver(errors.stream,isCurrent:()=>!disposed,report:reports.add);
    errors.add('HTTP 404');
    await Future<void>.delayed(Duration.zero);
    disposed=true;
    await observer.finish(promoted:false);
    expect(reports,isEmpty);
    expect(errors.hasListener,isFalse);
    await errors.close();
  });

}
