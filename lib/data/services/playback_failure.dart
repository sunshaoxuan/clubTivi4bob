import 'dart:async';

enum PlaybackFailureType { unknown, timeout, network, restricted, route }

PlaybackFailureType classifyPlaybackFailure(Object error) {
  final text = error.toString().toLowerCase();
  if (text.contains('403') || text.contains('451')) return PlaybackFailureType.restricted;
  if (text.contains('timeout') || text.contains('timed out')) return PlaybackFailureType.timeout;
  if (text.contains('network') || text.contains('socket') || text.contains('dns')) return PlaybackFailureType.network;
  if (text.contains('404') || text.contains('410') || text.contains('decode')) return PlaybackFailureType.route;
  return PlaybackFailureType.unknown;
}

/// Owns only the pre-promotion error listener. Reports fixed categories once.
class PreviewFailureObserver {
  PreviewFailureObserver(Stream<String> errors, {
    required this.isCurrent,
    required this.report,
  }) {
    _subscription = errors.listen(observe, onError: (Object error) => observe(error));
  }
  final bool Function() isCurrent;
  final void Function(PlaybackFailureType) report;
  StreamSubscription<String>? _subscription;
  PlaybackFailureType? _failure;
  bool _closed = false;
  Future<void>? _finishing;

  void observe(Object error) {
    if (_closed || !isCurrent()) return;
    final type = classifyPlaybackFailure(error);
    if (_failure == null || type.index > _failure!.index) _failure = type;
  }

  Future<void> finish({required bool promoted}) =>
      _finishing ??= _finish(promoted);

  Future<void> _finish(bool promoted) async {
    _closed = true;
    await _subscription?.cancel();
    _subscription = null;
    if (!promoted && isCurrent()) report(_failure ?? PlaybackFailureType.timeout);
  }
}
