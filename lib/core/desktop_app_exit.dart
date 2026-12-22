import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:window_manager/window_manager.dart';

import 'app_diagnostics.dart';

/// A closing or hidden native window may stop supplying vsync. Keep renderer
/// detachment bounded and request one framework warm-up frame when necessary.
/// Failure still prevents engine shutdown.
Future<void> detachDesktopRenderers({
  required Future<void> Function() endOfFrame,
  required void Function() warmUpFrame,
  Duration timeout = const Duration(seconds: 2),
}) async {
  final detached = endOfFrame();
  try {
    await detached.timeout(timeout);
  } on TimeoutException {
    AppDiagnostics.instance.log('desktop_exit_detach_warmup');
    warmUpFrame();
    await detached.timeout(timeout);
  }
}

/// Keep the original futures across retries. A timeout only stops the
/// caller waiting. It must never release a decoder or database prematurely.
class DesktopCleanup {
  DesktopCleanup({this.timeout = const Duration(seconds: 20)});
  final Duration timeout;
  final _jobs = <String, Future<void>>{};
  int _attempt = 0;

  Future<void> _start(String name, Future<void> Function() action) async {
    final clock = Stopwatch()..start();
    try {
      await Future<void>.sync(action);
      AppDiagnostics.instance.log('desktop_cleanup_completed', {
        'service': name,
        'elapsedMs': clock.elapsedMilliseconds,
      });
    } catch (error, stack) {
      _jobs.remove(name);
      AppDiagnostics.instance.recordError(
        'desktop_cleanup_$name',
        error,
        stack,
      );
      rethrow;
    }
  }

  Future<void> run(
    Map<String, Future<void> Function()> tasks, {
    required void Function() onLateSuccess,
  }) async {
    final attempt = ++_attempt;
    final pending = tasks.keys.toSet();
    final all = Future.wait<void>(
      tasks.entries.map((entry) {
        final name = entry.key;
        final job = _jobs.putIfAbsent(name, () => _start(name, entry.value));
        return job.whenComplete(() {
          pending.remove(name);
        });
      }),
    );
    await all.timeout(
      timeout,
      onTimeout: () {
        for (final name in pending) {
          AppDiagnostics.instance.log('desktop_cleanup_timeout', {
            'service': name,
          });
        }
        // Resume after a slow drain, unless a manual retry already took over.
        unawaited(
          all.then<void>((_) {
            if (_attempt == attempt) onLateSuccess();
          }, onError: (Object _, StackTrace _) {}),
        );
        throw TimeoutException('Waiting for ${pending.join(", ")}', timeout);
      },
    );
  }
}

/// Separate preparation from native close so platform exit requests cannot
/// recursively await their own close acknowledgement.
class DesktopAppExitController {
  DesktopAppExitController({required this.prepare, required this.closeNative});
  final Future<void> Function() prepare;
  final Future<void> Function() closeNative;
  final closing = ValueNotifier(false);
  final error = ValueNotifier<String?>(null);
  Future<void>? _preparation;
  Future<void>? _nativeClose;
  bool _prepared = false;

  bool get prepared => _prepared;

  Future<void> prepareExit(String reason) {
    if (_prepared) return Future<void>.value();
    return _preparation ??= _prepare(reason).catchError((
      Object failure,
      StackTrace stack,
    ) {
      _preparation = null;
      Error.throwWithStackTrace(failure, stack);
    });
  }

  Future<void> _prepare(String reason) async {
    closing.value = true;
    error.value = null;
    AppDiagnostics.instance.log('desktop_exit_requested', {'reason': reason});
    try {
      await prepare();
      _prepared = true;
      AppDiagnostics.instance.log('desktop_exit_cleanup_completed', {
        'reason': reason,
      });
    } catch (failure, stack) {
      error.value = '资源清理未完成，暂不关闭。请重试。';
      AppDiagnostics.instance.recordError(
        'desktop_exit_cleanup',
        failure,
        stack,
      );
      rethrow;
    }
  }

  Future<void> requestExit(String reason) =>
      _nativeClose ??= _close(reason).whenComplete(() => _nativeClose = null);

  Future<void> _close(String reason) async {
    await prepareExit(reason);
    try {
      await closeNative();
    } catch (failure, stack) {
      error.value = '关闭未完成，请重试。';
      AppDiagnostics.instance.recordError(
        'desktop_native_close',
        failure,
        stack,
      );
      rethrow;
    }
  }

  void dispose() {
    closing.dispose();
    error.dispose();
  }
}

/// All explicit desktop exit entry points carry an auditable reason.
class DesktopAppExit {
  static DesktopAppExitController? controller;

  static Future<void> request(String reason) =>
      controller?.requestExit(reason) ?? windowManager.close();
}
