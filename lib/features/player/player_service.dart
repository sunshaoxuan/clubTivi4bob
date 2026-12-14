import '../../data/services/playback_failure.dart';
import 'dart:convert';
import 'ios_native_media.dart';
import 'package:flutter/widgets.dart';
import 'dart:async';
import 'dart:io' show Platform;
import '../../core/playback_memory_budget.dart';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:media_kit/media_kit.dart';
import 'package:media_kit/src/player/native/player/real.dart' as native_player;
import 'package:media_kit_video/media_kit_video.dart';

import '../../core/app_diagnostics.dart';
import '../../core/player_resources.dart';
import '../../core/server_egress.dart';
import 'adaptive_buffer.dart';
import 'prepared_channel_commit_gate.dart';
import 'playback_stall_detector.dart';
import 'playback_open_deadline.dart';
import 'stream_proxy.dart';
import 'hls_buffer_proxy.dart';
import 'subtitle_preferences.dart';
import '../../data/services/channel_name_normalizer.dart';
import '../../data/services/stream_alternatives_service.dart';
import '../../data/services/stream_health_tracker.dart';
import '../../data/services/bobtv_community_service.dart';
import '../../data/services/route_identity.dart';
import '../../data/services/retired_route_guard.dart';
import '../providers/provider_manager.dart';
import '../providers/source_maintenance_coordinator.dart';
import '../casting/cast_service.dart';
import '../casting/local_cast_mute.dart';

class RouteSearchProgress {
  const RouteSearchProgress({
    required this.stage,
    required this.index,
    required this.total,
    this.label = '',
    this.active = false,
    this.background = false,
  });

  final String stage;
  final int index;
  final int total;
  final String label;
  final bool active;
  final bool background;
}

class AlternativePreviewState {
  const AlternativePreviewState({
    required this.stage,
    required this.index,
    required this.total,
    this.controller,
  });

  final String stage;
  final int index;
  final int total;
  final VideoController? controller;
  bool get ready => controller != null;
}

/// Reports one low-motion observation for a playback session.
class LowMotionFrameSequence {
  List<int>? _previous;
  int _matches = 0;
  bool _reported = false;

  bool add(List<int> fingerprint) {
    if (_reported || fingerprint.isEmpty) return false;
    final previous = _previous;
    _previous = fingerprint;
    _matches = previous != null &&
            PlayerService.framesAreNearlyIdentical(previous, fingerprint)
        ? _matches + 1
        : 0;
    if (_matches < 3) return false;
    _reported = true;
    return true;
  }
}

/// Manages video playback with stream failover support.
class PlayerService {
  // Debug-only instrumentation is excluded from release builds.
  static const _qaSilent = kDebugMode && bool.fromEnvironment('BOBTV_QA_SILENT');
  PlayerService({RetiredRouteGuard? retirementGuard})
      : _retirementGuard = retirementGuard {
    _retirementSubscription = retirementGuard?.changes.listen((_) {
      _retirementCleanup = _retirementCleanup.then((_) async {
        if (!_disposed) await _removeRetiredPlayback();
      }).catchError((Object error, StackTrace stack) {
        AppDiagnostics.instance.recordError('retired_playback_cleanup', error, stack);
      });
    });
  }

  final RetiredRouteGuard? _retirementGuard;
  StreamSubscription<Set<String>>? _retirementSubscription;
  Future<void> _retirementCleanup = Future.value();
  bool _disposed = false;
  ManagedPlayer? _subtitleWarmPlayer;
  int subtitleMediaPromotions = 0;

  bool _routeAllowed(String url) =>
      !_disposed && (_retirementGuard?.allowsCached(url) ?? true);

  Future<void> _openAllowedMedia(Player target, String url, {
    String? originalUrl,
  }) async {
    if (_disposed) throw const RetiredRouteException();
    Future<void> open() => target.open(Media(
      ServerEgress.mediaUrl(url), httpHeaders: ServerEgress.mediaHeaders(url),
    ));
    final guard = _retirementGuard;
    final endpoint = originalUrl ?? url;
    Future<void> stopRetired() async {
      if (!identical(target, _player) || (_currentUrl != null &&
          canonicalRouteUrl(_currentUrl!) == canonicalRouteUrl(endpoint))) {
        await target.stop();
      }
    }
    if (target is ManagedPlayer) {
      if (identical(target, _player)) {
        _bindSubtitleMediaRecovery(target, endpoint);
      }
      target.fallbackOpenGate = (operation) async {
        if (_disposed) throw const RetiredRouteException();
        if (_nativeMediaActive && identical(target, _player)) return;
        if (guard == null) {
          await operation();
        } else {
          await guard.open(endpoint, operation, stop: stopRetired);
        }
      };
    }
    if (guard == null) {
      await open();
    } else {
      await guard.open(endpoint, open, stop: stopRetired);
    }
  }

  void _bindSubtitleMediaRecovery(ManagedPlayer target, String url) {
    target.liveSubtitles.onMediaReady = () async {
      await _warmSubtitleMedia(target, url);
    };
    target.liveSubtitles.onRecoveryMediaReady = () =>
        _warmSubtitleMedia(target, url, afterOutage: true);
  }

  /// Keep the current decoder visible until the candidate can play. After an
  /// outage, also require a fresh verified subtitle window before handing off.
  Future<bool> _warmSubtitleMedia(
    ManagedPlayer original,
    String url, {
    bool afterOutage = false,
  }) async {
    if (_subtitleWarmPlayer != null ||
        !identical(_player, original) ||
        !_routeAllowed(url)) {
      return false;
    }
    final request = _channelSwitchGeneration;
    bool valid() =>
        !_disposed &&
        identical(_player, original) &&
        request == _channelSwitchGeneration &&
        _routeAllowed(url) &&
        (!afterOutage ||
            (_currentUrl == url && SubtitlePreferences.instance.enabled));
    bool handoffReady() => !afterOutage ||
        (original.state.playing &&
            !original.state.buffering &&
            SubtitlePreferences.instance.enabled);
    if (!valid()) return false;
    final candidate = ManagedPlayer(
      role: 'subtitle_warm',
      configuration: PlayerConfiguration(
        bufferSize: PlaybackMemoryBudget(tablet: Platform.isAndroid).warm,
        logLevel: MPVLogLevel.warn,
      ),
    );
    _subtitleWarmPlayer = candidate;
    candidate.subtitleStartupGrace = const Duration(seconds: 45);
    candidate.liveSubtitles.onMediaReady = null;
    candidate.liveSubtitles.onRecoveryMediaReady = null;
    var promoted = false;
    final started = Stopwatch()..start();
    try {
      final controller = _createVideoController(candidate);
      // The detached controller initializes in a post-frame callback.
      // Schedule that frame even while the active video has no Flutter rebuild.
      WidgetsBinding.instance.ensureVisualUpdate();
      await candidate.setVolume(0);
      final native = candidate.platform;
      if (native is native_player.NativePlayer) {
        await native.setProperty('mute', 'yes');
        await native.setProperty('cache-pause-wait', '4');
      }
      if (!valid()) return false;
      await _openAllowedMedia(candidate, url);
      final ready = await _waitForPreparedChannel(
        candidate,
        null,
        allowAudioOnly: _allowsAudioOnly,
        requireUltraHd: false,
        timeout: afterOutage
            ? const Duration(seconds: 150)
            : const Duration(seconds: 45),
        minimumCacheSeconds: 8,
        stillValid: () => valid() && candidate.liveSubtitles.hasAttachedMedia,
        extraReady: afterOutage
            ? () => handoffReady() &&
                (!candidate.liveSubtitles.usesClientAudio ||
                    candidate.liveSubtitles.hasVerifiedLocalCaptions)
            : null,
      );
      if (!ready || !valid() || !candidate.liveSubtitles.hasAttachedMedia) {
        throw StateError('subtitle_media_not_ready');
      }
      await candidate.setVolume(original.state.volume);
      if (!valid() || !handoffReady()) return false;
      await _promotePreparedChannel(
        candidate,
        controller,
        url,
        channelId: _currentChannelId,
        epgChannelId: _currentEpgChannelId,
        tvgId: _currentTvgId,
        channelName: _currentChannelName,
        vanityName: _currentVanityName,
        originalName: _currentOriginalName,
        failoverGroupUrls: _failoverGroupUrls,
        allowAudioOnly: _allowsAudioOnly,
        selectionRequest: request,
        stillValid: afterOutage
            ? () => valid() && handoffReady() &&
                candidate.state.playing && !candidate.state.buffering &&
                (!candidate.liveSubtitles.usesClientAudio ||
                    candidate.liveSubtitles.hasVerifiedLocalCaptions)
            : null,
      );
      promoted = identical(_player, candidate);
      if (promoted) {
        candidate.subtitleStartupGrace = const Duration(seconds: 10);
        _bindSubtitleMediaRecovery(candidate, url);
        subtitleMediaPromotions++;
        AppDiagnostics.instance.log('subtitle_media_prebuffered', {
          'elapsedMs': started.elapsedMilliseconds,
          'afterOutage': afterOutage,
        });
      }
    } catch (error, stack) {
      if (valid() && !afterOutage) {
        original.liveSubtitles.mediaUnavailable(url);
      }
      AppDiagnostics.instance.recordError(
        'subtitle_media_prebuffer',
        error,
        stack,
      );
    } finally {
      if (identical(_subtitleWarmPlayer, candidate)) _subtitleWarmPlayer = null;
      if (!promoted && !identical(_player, candidate))
        await candidate.dispose();
    }
    return promoted;
  }

  Future<void> _removeRetiredPlayback() async {
    final active = _currentUrl;
    final activeRetired = active != null && !_routeAllowed(active);
    final generation = _playGeneration;
    final alternatives = retirementAlternativeUrls;
    _failoverGroupUrls = _failoverGroupUrls?.where(_routeAllowed).toList();
    if (activeRetired && !_disposed && generation == _playGeneration) {
      // Stop the main signal first. stop() also releases all preview slots.
      final stoppedGeneration = _playGeneration + 1;
      await stop();
      if (_disposed || _playGeneration != stoppedGeneration || _currentUrl != null) return;
      if (castService?.isCasting == true) await castService!.stopCasting();
      if (_disposed || _playGeneration != stoppedGeneration || _currentUrl != null) return;
      AppDiagnostics.instance.log('retired_active_route_stopped', {
        'stream': AppDiagnostics.summarizeStreamUrl(active),
        'remainingCandidates': alternatives.length,
      });
      if (alternatives.isNotEmpty) {
        await playRetirementReplacement(alternatives.first, alternatives.skip(1).toList(),
            stage: '线路已淘汰，正在寻找替代线路');
      } else {
        routeSearchProgress.value = const RouteSearchProgress(
            stage: '线路已永久淘汰，暂无其他候选线路', index: 0, total: 0);
      }
      return;
    }
    // In-flight card opens own their decoder. Their guard and readiness checks
    // abandon a retired candidate and continue with the remaining routes.
    if (preparedChannelUrl != null && !_routeAllowed(preparedChannelUrl!)) {
      await discardPreparedChannel();
    }
    if (_disposed) return;
    if (_warmUrl != null && !_routeAllowed(_warmUrl!)) {
      await _disposeWarmPlayer();
    }
    if (_disposed) return;
    if (_alternativePreviewUrl != null && !_routeAllowed(_alternativePreviewUrl!)) {
      if (alternativePreviewState.value?.ready == true) {
        await discardAlternativePreview();
      } else {
        // The search owns an in-flight native open and disposes it on return.
        ++_alternativePreviewGeneration;
        alternativePreviewState.value = null;
      }
    }
  }

  CastService? castService;
  LocalCastMute? _localCastMute;
  Player? _localCastMuteOwner;

  Future<void> syncLocalCastMute(bool casting) async {
    // Ordinary playback and pre-initialization status events are untouched.
    final p = _player;
    if (p == null || !_playerReady) return;
    final np = p.platform;
    if (np is! native_player.NativePlayer) return;
    if (!identical(_localCastMuteOwner, p)) {
      _localCastMute?.dispose(); _localCastMute = null; _localCastMuteOwner = p;
    }
    _localCastMute ??= LocalCastMute(
      readMute: () async => await np.getProperty('mute') == 'yes',
      writeMute: (muted) => np.setProperty('mute', (muted || _qaSilent) ? 'yes' : 'no'),
    );
    try {
      await _localCastMute!.update(casting || _nativeMediaActive);
    } catch (error) {
      AppDiagnostics.instance.log('cast_local_mute_error', {
        'errorType': error.runtimeType.toString(),
      });
    }
  }
  static const minimumUltraHdVideoBitrate = 8000000.0;

  Player? _player;
  bool get usesLocalSubtitleAudio =>
      _player is ManagedPlayer &&
      (_player as ManagedPlayer).liveSubtitles.usesClientAudio;
  VideoController? _videoController;
  final ValueNotifier<VideoController?> activeVideoController = ValueNotifier(null);
  final ValueNotifier<VideoController?> previewVideoController = ValueNotifier(null);
  final ValueNotifier<RouteSearchProgress?> channelPreviewProgress =
      ValueNotifier(null);
  final ValueNotifier<RouteSearchProgress?> routeSearchProgress =
      ValueNotifier(null);
  final ValueNotifier<AlternativePreviewState?> alternativePreviewState =
      ValueNotifier(null);
  _PreparedChannel? _preparedChannel;
  final _preparedCommitGate = PreparedChannelCommitGate();
  Timer? _preparedChannelTimeout;
  String? get preparedChannelId => _preparedChannel?.channelId;
  String? get preparedChannelUrl => _preparedChannel?.url;
  final _activePlayerController = StreamController<Player>.broadcast();
  Stream<Player> get activePlayerStream => _activePlayerController.stream;
  final ValueNotifier<bool> channelSwitching = ValueNotifier(false);
  int _channelSwitchGeneration = 0;
  bool _preparingChannelSwitch = false;
  final AdaptiveBufferManager _bufferManager = AdaptiveBufferManager();
  bool _isBuffering = false;
  DateTime? _bufferStartTime;
  StreamSubscription<Tracks>? _tracksSub;
  StreamSubscription<String>? _playbackErrorLogSub;
  StreamSubscription<bool>? _playingLogSub;
  StreamSubscription<PlayerLog>? _macAudioLogSub;
  DateTime? _bufferLogStart;

  // Buffer health tracking (persists across info dialog opens)
  final List<bool> bufferHistory = List.filled(60, false, growable: true);
  int bufferEventCount = 0;
  int bufferingSeconds = 0;
  bool _trackingBuffering = false;
  Timer? _bufferTrackTimer;
  StreamSubscription<bool>? _bufferTrackSub;

  /// Buffer stall threshold before triggering failover.
  static const bufferStallThreshold = Duration(seconds: 3);

  // Auto-failover state
  String? _currentUrl;
  String? _currentChannelId;
  String? _currentEpgChannelId;
  String? _currentTvgId;
  String? _currentChannelName;
  String? _currentVanityName;
  String? _currentOriginalName;
  StreamAlternativesService? _alternatives;
  StreamHealthTracker? _healthTracker;
  Timer? _failoverCheckTimer;
  final PlaybackStallDetector _stallDetector = PlaybackStallDetector();
  final RepeatedShortBufferDetector _shortBufferDetector =
      RepeatedShortBufferDetector();
  DateTime? _briefFreezeStartedAt;
  bool _failoverMonitorBusy = false;
  final StreamProxy _streamProxy = StreamProxy();
  bool _proxyActive = false;

  // ── Warm failover: background pre-buffer player ──
  Player? _warmPlayer;
  String? _warmUrl;
  bool _warmReady = false;
  StreamSubscription<bool>? _warmBufferSub;
  Timer? _warmTimeoutTimer;
  Future<void>? _warmSetupFuture;
  int _warmGeneration = 0;
  bool _autoFailoverInProgress = false;
  DateTime? _failoverRetryNotBefore;
  Player? _alternativePreviewPlayer;
  String? _alternativePreviewUrl;
  Timer? _alternativePreviewMonitor;
  int _alternativePreviewGeneration = 0;
  final Set<String> _alternativeTriedUrls = {};
  DateTime? _alternativeRetryNotBefore;
  int _playGeneration = 0;
  int _rewardedPlaybackGeneration = -1;
  final Set<String> _rewardedPlaybackUrls = {};
  final Set<String> _failedFailoverUrls = {};
  final Set<String> _manuallyRejectedUrls = {};
  bool _requiresUltraHd = false;
  bool _allowsAudioOnly = false;
  bool _compatibilityDecoding = false;
  bool get compatibilityDecoding => _compatibilityDecoding;
  Timer? _qualityCheckTimer;
  Timer? _videoCheckTimer;
  Timer? _staticFrameTimer;
  LowMotionFrameSequence _lowMotionFrames = LowMotionFrameSequence();
  bool _staticFrameSampleBusy = false;

  /// Broadcast current stream URL changes (for UI like failover dialog).
  final _currentUrlController = StreamController<String?>.broadcast();
  final _failoverSwitchingController = StreamController<bool>.broadcast();
  bool _failoverSwitching = false;
  Stream<String?> get currentUrlStream => _currentUrlController.stream;
  Stream<bool> get failoverSwitchingStream =>
      _failoverSwitchingController.stream;
  bool get failoverSwitching => _failoverSwitching;
  String? get currentUrl => _currentUrl;
  List<String> get currentAlternativeUrls => _getFailoverAlternatives();
  List<String> get retirementAlternativeUrls =>
      _getFailoverAlternatives(includePreviouslyFailed: true);
  final Map<String, Set<String>> _transferredRouteExclusions = {};
  String get _transferScope => '${_currentChannelId ?? ''}\n${_currentChannelName ?? ''}';

  void routeOwnershipIndexUpdated() => _transferredRouteExclusions.clear();

  /// Ownership changes do not lower a route's health or retire it globally.
  Future<void> handleTransferredRoute(String url) async {
    final route = canonicalRouteUrl(url);
    final active =
        _currentUrl != null && canonicalRouteUrl(_currentUrl!) == route;
    final alternatives = retirementAlternativeUrls
        .where((candidate) => canonicalRouteUrl(candidate) != route)
        .toList();
    if (active ||
        currentAlternativeUrls.any(
          (candidate) => canonicalRouteUrl(candidate) == route,
        )) {
      _transferredRouteExclusions
          .putIfAbsent(_transferScope, () => {})
          .add(route);
      _failoverGroupUrls = alternatives;
    }
    if (active) {
      await stop();
      if (alternatives.isNotEmpty) {
        await playRetirementReplacement(
          alternatives.first,
          alternatives.skip(1).toList(),
          stage: '线路转移后寻找替代线路',
        );
      } else {
        routeSearchProgress.value = const RouteSearchProgress(
          stage: '线路已转移，原频道暂无其他线路',
          index: 0,
          total: 0,
        );
      }
    } else {
      await _disposeWarmPlayer();
      if (preparedChannelUrl != null &&
          canonicalRouteUrl(preparedChannelUrl!) == route) {
        await discardPreparedChannel();
      }
    }
  }

  int get currentCandidateCount => _currentUrl == null ? 0 :
      1 + _getFailoverAlternatives(includePreviouslyFailed: true).length;

  static String routeLabel(String url) {
    final uri = Uri.tryParse(url.split('|').first.trim());
    if (uri == null || uri.host.isEmpty) return '未知来源';
    final segments = uri.pathSegments.where((part) => part.isNotEmpty).toList();
    final tail = segments.isEmpty ? '' : segments.last;
    final concise = tail.length > 24 ? '${tail.substring(0, 24)}…' : tail;
    return concise.isEmpty ? uri.host : '${uri.host} / $concise';
  }
  String? get castUrl =>
      _proxyActive ? (_streamProxy.localUrl ?? _currentUrl) : _currentUrl;
  String? get currentChannelId => _currentChannelId;

  Future<bool> switchCurrentRoute(String url, {
    bool onlyRequestedRoute = false,
  }) async {
    final current = _currentUrl;
    if (current == null || url.isEmpty) return false;
    await _retirementGuard?.refresh();
    if (!_routeAllowed(url)) return false;
    if (current == url) return true;
    final switched = await switchChannel(
      url,
      channelId: _currentChannelId,
      epgChannelId: _currentEpgChannelId,
      tvgId: _currentTvgId,
      channelName: _currentChannelName,
      vanityName: _currentVanityName,
      originalName: _currentOriginalName,
      failoverGroupUrls: _getFailoverAlternatives()
          .where((candidate) => candidate != url)
          .toList(),
      allowAudioOnly: _allowsAudioOnly,
      preferRequestedRoute: true,
      onlyRequestedRoute: onlyRequestedRoute,
    );
    if (switched && _currentUrl != null && _currentUrl != current) {
      // A manual skip is a quality verdict. Keep automatic failover from
      // immediately returning to the skipped route.
      _healthTracker?.recordStall(current);
      _failedFailoverUrls.add(current);
      _manuallyRejectedUrls.add(canonicalRouteUrl(current));
      AppDiagnostics.instance.log('manual_route_skipped', {
        'channel': _currentChannelName,
        'skippedStream': AppDiagnostics.summarizeStreamUrl(current),
        'activeStream': AppDiagnostics.summarizeStreamUrl(_currentUrl!),
      });
    }
    return switched;
  }

  /// Starts a replacement after the rejected route has been stopped.
  Future<bool> playRetirementReplacement(
    String url,
    List<String> remainingAlternatives, {
    String stage = '淘汰后寻找新线路',
  }) async {
    final candidates = _rankCandidateUrls([url, ...remainingAlternatives])
        .where((candidate) => candidate.isNotEmpty &&
            !_manuallyRejectedUrls.contains(canonicalRouteUrl(candidate)))
        .toList();
    if (candidates.isEmpty) {
      routeSearchProgress.value = const RouteSearchProgress(
          stage: '当前频道没有其他候选线路', index: 0, total: 0);
      if (_currentChannelName != null) {
        onSourcesExhausted?.call(_currentChannelName!);
      }
      return false;
    }
    final generation = _playGeneration;
    _failoverGroupUrls = candidates;
    _setFailoverSwitching(true);
    try {
      for (var index = 0; index < candidates.length; index++) {
        if (generation != _playGeneration) return false;
        final candidate = candidates[index];
        routeSearchProgress.value = RouteSearchProgress(
          stage: stage, index: index + 1,
          total: candidates.length, label: routeLabel(candidate), active: true,
        );
        if (await _switchWithVerification(candidate, generation)) {
          _currentUrlController.add(candidate);
          startBufferTracking();
          _startFailoverMonitor();
          _startStaticFrameMonitor(candidate, generation);
          AppDiagnostics.instance.updatePlaybackContext(
              channelName: _currentChannelName, streamUrl: candidate);
          routeSearchProgress.value = null;
          return true;
        }
      }
      if (generation == _playGeneration) {
        await stop();
        routeSearchProgress.value = RouteSearchProgress(
          stage: '候选线路均未播放成功',
          index: candidates.length, total: candidates.length,
        );
        if (_currentChannelName != null) {
          onSourcesExhausted?.call(_currentChannelName!);
        }
      }
      return false;
    } finally {
      _setFailoverSwitching(false);
    }
  }

  void rejectCurrentRoute() {
    final url = _currentUrl;
    if (url == null) return;
    _healthTracker?.recordStall(url);
    _failedFailoverUrls.add(url);
    _manuallyRejectedUrls.add(canonicalRouteUrl(url));
  }

  void _setFailoverSwitching(bool value) {
    if (_failoverSwitching == value) return;
    _failoverSwitching = value;
    if (!_failoverSwitchingController.isClosed) {
      _failoverSwitchingController.add(value);
    }
  }

  /// Callback invoked when auto-failover switches streams.
  /// Provides the provider name or URL fragment for UI toast.
  void Function(String message)? onFailover;
  void Function(String channelName)? onSourcesExhausted;
  void Function(String? channelId, String url, bool playable)?
      onReviewedPlaybackVerdict;

  /// The channel ID that failover most recently switched to, if available.
  String? lastFailoverChannelId;

  bool _playerReady = false;
  final _playerReadyCompleter = Completer<void>();

  Player get player {
    if (_player == null) {
      _player = ManagedPlayer(role: 'main',
        configuration: PlayerConfiguration(
          bufferSize: PlaybackMemoryBudget(tablet: Platform.isAndroid).main,
          logLevel: MPVLogLevel.warn,
        ),
      );
      _initPlayer(_player!);
      _bindPlayerLogs(_player!);
      AppDiagnostics.instance.log('player_created', {
        'bufferSizeBytes': PlaybackMemoryBudget(tablet: Platform.isAndroid).main,
      });
    }
    return _player!;
  }

  void _bindPlayerLogs(Player active) {
    unawaited(_playbackErrorLogSub?.cancel());
    unawaited(_playingLogSub?.cancel());
    unawaited(_macAudioLogSub?.cancel());
    _playbackErrorLogSub = active.stream.error.listen((message) {
        AppDiagnostics.instance.log('player_error', {
          'message': message,
          'channel': _currentChannelName,
          'stream': _currentUrl == null
              ? null
              : AppDiagnostics.summarizeStreamUrl(_currentUrl!),
        });
      });
      _playingLogSub = active.stream.playing.distinct().listen((playing) {
        if (_nativeMediaActive && playing && identical(active, _player)) {
          unawaited(active.pause());
        }
        AppDiagnostics.instance.log('playing_changed', {
          'playing': playing,
          'channel': _currentChannelName,
        });
      });
    if (Platform.isMacOS) {
      _macAudioLogSub = active.stream.log.listen((entry) {
        final message = entry.text.toLowerCase();
        if (!message.contains('underrun') &&
            !message.contains('underflow') &&
            !message.contains('audio device') &&
            !message.contains('aac') &&
            !message.contains('audio decoder')) return;
        AppDiagnostics.instance.log('mac_audio_warning', {
          'prefix': entry.prefix,
          'level': entry.level,
          'message': entry.text.trim(),
          'channel': _currentChannelName,
        });
      });
    }
  }

  Future<void> _initPlayer(Player p) async {
    final np = p.platform;
    if (np is native_player.NativePlayer) {
      if (Platform.isMacOS) {
        // Keep the device's channel layout, test integer CoreAudio output,
        // and retain the buffer that reduced audible interruptions.
        await np.setProperty('audio-buffer', '0.8');
        await np.setProperty('audio-samplerate', '48000');
        await np.setProperty('audio-format', 's16');
        await np.setProperty('audio-normalize-downmix', 'no');
        await np.setProperty('af', '');
      } else {
        await np.setProperty('audio-channels', 'stereo');
        await np.setProperty('audio-normalize-downmix', 'yes');
        await np.setProperty(
          'af', Platform.isAndroid ? '' : 'loudnorm=I=-14:TP=-1:LRA=13',
        );
      }
      // Disable SPDIF passthrough which can cause silent output
      await np.setProperty('audio-spdif', '');
      // Volume
      await np.setProperty('volume', '100');
      await np.setProperty('mute', _qaSilent ? 'yes' : 'no');
      if (_qaSilent) {
        AppDiagnostics.instance.log('qa_silent_player', {
          'muted': await np.getProperty('mute') == 'yes',
        });
      }
      // AndroidVideoController owns vo/hwdec and the Surface lifecycle.
      // Setting vo=gpu before a valid wid can crash libmpv. Its auto-safe
      // decoder selection also retains fallback for older tablet chipsets.
    }
    await p.setVolume(100);
    _playerReady = true;
    _playerReadyCompleter.complete();
    AppDiagnostics.instance.log('player_ready', {
      'audioProfile': Platform.isMacOS
          ? 'macos_48khz_s16_buffer_0_8'
          : Platform.isAndroid ? 'android_stereo' : 'normalized',
    });
  }

  /// Wait for player properties to be applied before playback.
  Future<void> _ensureReady() async {
    if (!_playerReady) {
      // Access player to trigger creation if needed
      player; // ignore: unnecessary_statements
      await _playerReadyCompleter.future;
    }
  }

  VideoController get videoController {
    _videoController ??= _createVideoController(player);
    if (activeVideoController.value == null) {
      activeVideoController.value = _videoController;
    }
    return _videoController!;
  }

  VideoController _createVideoController(Player target) => VideoController(
        target,
        configuration: VideoControllerConfiguration(
          hwdec: Platform.isMacOS && _compatibilityDecoding ? 'no' : null,
        ),
      );

  /// Switches the current Mac decoder for a controlled comparison on the
  /// same stream. New preview and main players inherit this session setting.
  Future<bool> setCompatibilityDecoding(bool enabled) async {
    if (!Platform.isMacOS) return false;
    final active = _player;
    final native = active?.platform;
    if (native is! native_player.NativePlayer) return false;
    try {
      await native.setProperty('hwdec', enabled ? 'no' : 'auto');
    } catch (error) {
      AppDiagnostics.instance.log('video_decoder_mode_failed', {
        'error': error.toString(),
      });
      return false;
    }
    _compatibilityDecoding = enabled;
    for (final other in <Player?>[
      _preparedChannel?.player,
      _alternativePreviewPlayer,
    ]) {
      final otherNative = other?.platform;
      if (otherNative is native_player.NativePlayer) {
        try {
          await otherNative.setProperty('hwdec', enabled ? 'no' : 'auto');
        } catch (_) {}
      }
    }
    final url = _currentUrl;
    AppDiagnostics.instance.log('video_decoder_mode_changed', {
      'mode': enabled ? 'software' : 'auto',
      'channel': _currentChannelName,
      'stream': url == null ? null : AppDiagnostics.summarizeStreamUrl(url),
    });
    if (url != null && active != null) {
      Timer(const Duration(seconds: 5), () {
        if (identical(_player, active) && _currentUrl == url) {
          unawaited(_logVideoMetrics(active, url,
              _currentChannelName, 'main_after_decoder_change'));
        }
      });
    }
    return true;
  }

  /// Inject services for auto-failover (call once at startup).
  void configureFailover(
    StreamAlternativesService alternatives,
    StreamHealthTracker health,
  ) {
    _alternatives = alternatives;
    _healthTracker = health;
  }

  void _recordPlaybackReadyOnce(String url, int generation, {
    bool alreadyCredited = false,
  }) {
    if (generation != _playGeneration || _currentUrl != url || !_routeAllowed(url)) return;
    if (_rewardedPlaybackGeneration != generation) {
      _rewardedPlaybackGeneration = generation;
      _rewardedPlaybackUrls.clear();
    }
    if (_rewardedPlaybackUrls.add(url)) {
      if (!alreadyCredited) _healthTracker?.recordPlaybackSuccess(url);
      onReviewedPlaybackVerdict?.call(_currentChannelId, url, true);
      if (Platform.isMacOS) {
        unawaited(_logMacAudioOutput(url, generation));
      }
      final currentPlayer = player;
      unawaited(_logVideoMetrics(currentPlayer, url,
          _currentChannelName, 'main'));
      Timer(const Duration(seconds: 10), () {
        if (generation == _playGeneration &&
            _currentUrl == url && identical(_player, currentPlayer)) {
          unawaited(_logVideoMetrics(currentPlayer, url,
              _currentChannelName, 'main_after_10s'));
        }
      });
      if (routeSearchProgress.value?.active == true) {
        routeSearchProgress.value = null;
      }
    }
  }

  Future<void> _logMacAudioOutput(String url, int generation) async {
    final results = await Future.wait([
      getMpvProperty('current-ao'),
      getMpvProperty('audio-codec-name'),
      getMpvProperty('audio-params'),
      getMpvProperty('audio-out-params'),
    ]);
    if (generation != _playGeneration || _currentUrl != url) return;
    AppDiagnostics.instance.log('mac_audio_output', {
      'channel': _currentChannelName,
      'stream': AppDiagnostics.summarizeStreamUrl(url),
      'output': results[0],
      'codec': results[1],
      'inputParams': results[2],
      'outputParams': results[3],
    });
  }

  /// Capture decoder and presentation data for a specific player. This also
  /// covers card previews, which do not use the active player accessor.
  Future<void> _logVideoMetrics(
      Player target, String url, String? channel, String role) async {
    final native = target.platform;
    if (native is! native_player.NativePlayer) return;
    const properties = <String>[
      'video-codec-name',
      'hwdec-current',
      'video-params/pixelformat',
      'video-frame-info/interlaced',
      'video-frame-info/tff',
      'container-fps',
      'estimated-vf-fps',
      'decoder-frame-drop-count',
      'frame-drop-count',
      'vo-delayed-frame-count',
    ];
    final values = <String, String?>{};
    for (final property in properties) {
      try {
        values[property] = await native.getProperty(property);
      } catch (_) {
        values[property] = null;
      }
    }
    AppDiagnostics.instance.log('video_decoder_metrics', {
      'role': role,
      'channel': channel,
      'stream': AppDiagnostics.summarizeStreamUrl(url),
      'width': target.state.width,
      'height': target.state.height,
      'buffering': target.state.buffering,
      'properties': values,
    });
  }

  /// Replaces screen-supplied alternatives after a source visibility filter
  /// changes and drops any route that was already warming in the background.
  Future<void> updateFailoverAlternatives(List<String>? urls) async {
    _failoverGroupUrls = urls;
    await _disposeWarmPlayer();
  }

  // Failover group override: manual alternatives from user-created groups
  List<String>? _failoverGroupUrls;

  /// Keep the active programme running while a silent decoder prepares the
  /// requested channel. Only one candidate is decoded at a time.
  Future<bool> switchChannel(
    String url, {
    String? channelId,
    String? epgChannelId,
    String? tvgId,
    String? channelName,
    String? vanityName,
    String? originalName,
    List<String>? failoverGroupUrls,
    bool allowAudioOnly = false,
    bool previewOnly = false,
    bool preferRequestedRoute = false,
    bool onlyRequestedRoute = false,
  }) async {
    // Reviewed provider replacements must resolve before retired-route checks,
    // so a saved favourite of the expired UK 6065 configuration can still open.
    if (isActionMoviesUk(url)) url = currentActionMoviesMaster(url).toString();
    final request = ++_channelSwitchGeneration;
    await _retirementGuard?.refresh();
    if (request != _channelSwitchGeneration || _disposed) return false;
    await discardAlternativePreview();
    await discardPreparedChannel(invalidateRequest: false);
    if (request != _channelSwitchGeneration) return false;
    if (_currentUrl == null ||
        !(player.state.playing || player.state.buffering)) {
      await play(url,
          channelId: channelId,
          epgChannelId: epgChannelId,
          tvgId: tvgId,
          channelName: channelName,
          vanityName: vanityName,
          originalName: originalName,
          failoverGroupUrls: failoverGroupUrls,
          allowAudioOnly: allowAudioOnly);
      return _currentUrl != null;
    }
    if (_currentChannelId == channelId && _currentUrl == url) return true;

    _preparingChannelSwitch = true;
    channelSwitching.value = true;
    final candidateUrls = <String>[
      url,
      if (!onlyRequestedRoute) ...?failoverGroupUrls,
    ];
    if (!onlyRequestedRoute && _alternatives != null) {
      candidateUrls.addAll(_alternatives!.getAlternatives(
        channelId: channelId ?? '',
        epgChannelId: epgChannelId,
        tvgId: tvgId,
        channelName: channelName,
        vanityName: vanityName,
        originalName: originalName,
        excludeUrl: url,
      ));
    }
    await _healthTracker?.prepare(candidateUrls);
    if (request != _channelSwitchGeneration) return false;
    final candidates = _rankCandidateUrls(
      candidateUrls.where((route) => route.isNotEmpty &&
          (!preferRequestedRoute || route != _currentUrl)),
      preferredUrl: preferRequestedRoute ? url : null,
    ).toList();
    AppDiagnostics.instance.log('channel_preload_started', {
      'channel': channelName,
      'candidateCount': candidates.length,
    });
    await _disposeWarmPlayer();

    try {
      for (var candidateIndex = 0;
          candidateIndex < candidates.length;
          candidateIndex++) {
        if (request != _channelSwitchGeneration) return false;
        final candidateUrl = candidates[candidateIndex];
        if (!_routeAllowed(candidateUrl)) continue;
        AppDiagnostics.instance.log('channel_preload_candidate_started', {
          'channel': channelName,
          'index': candidateIndex + 1,
          'stream': AppDiagnostics.summarizeStreamUrl(candidateUrl),
        });
        if (previewOnly) {
          channelPreviewProgress.value = RouteSearchProgress(
            stage: '正在检查线路',
            index: candidateIndex + 1,
            total: candidates.length,
            active: true,
          );
        } else {
          routeSearchProgress.value = RouteSearchProgress(
            stage: '正在切换频道',
            index: candidateIndex + 1,
            total: candidates.length,
            label: routeLabel(candidateUrl),
            active: true,
          );
        }
        final candidate = ManagedPlayer(role: 'channel_preview',
          configuration: PlayerConfiguration(
            bufferSize: PlaybackMemoryBudget(tablet: Platform.isAndroid).preview,
            logLevel: MPVLogLevel.warn,
          ),
        );
        var promoted = false;
        final failureObserver = PreviewFailureObserver(candidate.stream.error,
          isCurrent: () => !_disposed && request == _channelSwitchGeneration && _routeAllowed(candidateUrl),
          report: (type) => _healthTracker?.recordClassifiedFailure(candidateUrl, type),
        );
        _healthTracker?.recordAttempt(candidateUrl);
        try {
          final native = candidate.platform;
          if (native is native_player.NativePlayer) {
            await native.setProperty('mute', 'yes');
            if (Platform.isMacOS) {
              await native.setProperty('audio-buffer', '0.8');
              await native.setProperty('audio-samplerate', '48000');
              await native.setProperty('audio-format', 's16');
            } else {
              await native.setProperty('audio-channels', 'stereo');
            }
          }
          await candidate.setVolume(0);
          final controller = _createVideoController(candidate);
          await _openAllowedMedia(candidate, candidateUrl)
              .timeout(const Duration(seconds: 6));
          final ready = await _waitForPreparedChannel(
            candidate,
            request,
            allowAudioOnly: allowAudioOnly,
            requireUltraHd: ChannelNameNormalizer.isUltraHd(
                    channelName ?? '') ||
                ChannelNameNormalizer.isUltraHd(originalName ?? '') ||
                ChannelNameNormalizer.isUltraHd(tvgId ?? ''),
            stillValid: () => _routeAllowed(candidateUrl),
          );
          if (ready && request == _channelSwitchGeneration && _routeAllowed(candidateUrl)) {
            if (previewOnly) {
              _healthTracker?.recordPlaybackSuccess(candidateUrl);
              // Ownership passes to the service while the preview is visible.
              promoted = true;
              _preparedChannel = _PreparedChannel(
                player: candidate,
                controller: controller,
                url: candidateUrl,
                channelId: channelId,
                epgChannelId: epgChannelId,
                tvgId: tvgId,
                channelName: channelName,
                vanityName: vanityName,
                originalName: originalName,
                failoverGroupUrls: failoverGroupUrls,
                allowAudioOnly: allowAudioOnly,
              );
              previewVideoController.value = controller;
              _preparedChannelTimeout = Timer(const Duration(minutes: 2), () {
                unawaited(discardPreparedChannel());
              });
              AppDiagnostics.instance.log('channel_preview_ready', {
                'channel': channelName,
                'stream': AppDiagnostics.summarizeStreamUrl(candidateUrl),
              });
              unawaited(_logVideoMetrics(candidate, candidateUrl,
                  channelName, 'card_preview'));
              Timer(const Duration(seconds: 10), () {
                if (identical(_preparedChannel?.player, candidate)) {
                  unawaited(_logVideoMetrics(candidate, candidateUrl,
                      channelName, 'card_preview_after_10s'));
                }
              });
              return true;
            }
            await candidate.setVolume(player.state.volume)
                .timeout(const Duration(seconds: 2));
            await _promotePreparedChannel(
              candidate,
              controller,
              candidateUrl,
              channelId: channelId,
              epgChannelId: epgChannelId,
              tvgId: tvgId,
              channelName: channelName,
              vanityName: vanityName,
              originalName: originalName,
              failoverGroupUrls: failoverGroupUrls,
              allowAudioOnly: allowAudioOnly,
              selectionRequest: request,
            );
            promoted = true;
            if (request != _channelSwitchGeneration ||
                !identical(_player, candidate)) return false;
            _recordPlaybackReadyOnce(candidateUrl, _playGeneration);
            AppDiagnostics.instance.log('channel_preload_committed', {
              'channel': channelName,
              'stream': AppDiagnostics.summarizeStreamUrl(candidateUrl),
            });
            return true;
          }
        } catch (error) {
          failureObserver.observe(error);
          AppDiagnostics.instance.log('channel_preload_candidate_failed', {
            'channel': channelName,
            'error': error.toString(),
          });
        } finally {
          await failureObserver.finish(promoted: promoted || identical(_player, candidate));
          if (!promoted && !identical(_player, candidate)) {
            try {
              await candidate.dispose().timeout(const Duration(seconds: 2));
            } catch (_) {}
          }
        }
      }
      if (request == _channelSwitchGeneration) {
        AppDiagnostics.instance.log('channel_preload_failed', {
          'channel': channelName,
          'candidateCount': candidates.length,
        });
      }
      return false;
    } finally {
      if (request == _channelSwitchGeneration) {
        _preparingChannelSwitch = false;
        channelSwitching.value = false;
        channelPreviewProgress.value = null;
        if (!previewOnly) routeSearchProgress.value = null;
      }
    }
  }

  Future<void> discardPreparedChannel({bool invalidateRequest = true}) async {
    if (invalidateRequest) ++_channelSwitchGeneration;
    _preparingChannelSwitch = false;
    channelSwitching.value = false;
    if (invalidateRequest) routeSearchProgress.value = null;
    _preparedChannelTimeout?.cancel();
    _preparedChannelTimeout = null;
    final prepared = _preparedChannel;
    _preparedChannel = null;
    previewVideoController.value = null;
    channelPreviewProgress.value = null;
    if (prepared != null && !identical(_player, prepared.player)) {
      try {
        await prepared.player.dispose().timeout(const Duration(seconds: 2));
      } catch (error) {
        AppDiagnostics.instance.log('channel_preview_dispose_failed', {
          'error': error.toString(),
        });
      }
    }
  }

  Future<bool> commitPreparedChannel(String? channelId) async {
    final prepared = _preparedChannel;
    if (prepared == null || prepared.channelId != channelId) return false;
    // Reuse the already verified decoder. The promotion below still performs
    // the durable retirement check, so do not read it twice on this fast path.
    if (!_routeAllowed(prepared.url)) {
      await discardPreparedChannel();
      return false;
    }
    var request = 0;
    bool current() => request == _channelSwitchGeneration &&
        identical(_preparedChannel, prepared) && _routeAllowed(prepared.url);
    try {
      return await _preparedCommitGate.run(
        owner: prepared,
        onStart: () {
          request = ++_channelSwitchGeneration;
          _preparingChannelSwitch = true;
          channelSwitching.value = true;
          _preparedChannelTimeout?.cancel();
          _preparedChannelTimeout = null;
        },
        isCurrent: current,
        // A prepared object exists only after the first decoded preview passed
        // validation. Buffering after that does not invalidate its ownership.
        promote: () => _commitReadyPreparedChannel(prepared, request),
      );
    } catch (error) {
      AppDiagnostics.instance.log('channel_preview_commit_failed', {
        'channel': prepared.channelName, 'error': error.toString(),
      });
      return false;
    } finally {
      if (request != 0 && request == _channelSwitchGeneration) {
        _preparingChannelSwitch = false;
        channelSwitching.value = false;
        channelPreviewProgress.value = null;
        if (identical(_preparedChannel, prepared)) {
          _preparedChannelTimeout = Timer(const Duration(minutes: 2), () {
            if (identical(_preparedChannel, prepared)) {
              unawaited(discardPreparedChannel());
            }
          });
        }
      }
    }
  }

  Future<bool> _commitReadyPreparedChannel(
    _PreparedChannel prepared,
    int request,
  ) async {
    final handoff = Stopwatch()..start();
    bool current() => request == _channelSwitchGeneration &&
        identical(_preparedChannel, prepared) && _routeAllowed(prepared.url);
    await _setHandoffVolume(prepared.player, player.state.volume)
        .timeout(const Duration(seconds: 2));
    if (!current()) return false;
    await _promotePreparedChannel(
      prepared.player,
      prepared.controller,
      prepared.url,
      channelId: prepared.channelId,
      epgChannelId: prepared.epgChannelId,
      tvgId: prepared.tvgId,
      channelName: prepared.channelName,
      vanityName: prepared.vanityName,
      originalName: prepared.originalName,
      failoverGroupUrls: prepared.failoverGroupUrls,
      allowAudioOnly: prepared.allowAudioOnly,
      selectionRequest: request,
    );
    if (identical(_preparedChannel, prepared)) {
      _preparedChannel = null;
      previewVideoController.value = null;
    }
    if (!identical(_player, prepared.player)) return false;
    _recordPlaybackReadyOnce(
      prepared.url, _playGeneration, alreadyCredited: true);
    AppDiagnostics.instance.log('channel_preview_committed', {
      'channel': prepared.channelName,
      'elapsedMs': handoff.elapsedMilliseconds,
    });
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_disposed || !identical(_player, prepared.player)) return;
      AppDiagnostics.instance.log('channel_preview_ui_frame', {
        'channel': prepared.channelName,
        'elapsedMs': handoff.elapsedMilliseconds,
      });
    });
    WidgetsBinding.instance.ensureVisualUpdate();
    return true;
  }

  Future<void> _setHandoffVolume(Player target, double volume) {
    final platform = target.platform;
    // A decoded preview owns a separate mpv core. Its volume command must not
    // queue behind stop/dispose on an unrelated core's shared SDK lock. Keep
    // the asynchronous native property acknowledgement and ownership checks.
    return platform is native_player.NativePlayer
        ? platform.setVolume(volume, synchronized: false)
        : target.setVolume(volume);
  }

  Future<bool> _waitForPreparedChannel(
    Player candidate,
    int? request, {
    required bool allowAudioOnly,
    required bool requireUltraHd,
    bool Function()? stillValid,
    bool Function()? extraReady,
    Duration timeout = const Duration(seconds: 15),
    double minimumCacheSeconds = 0,
  }) async {
    final deadline = DateTime.now().add(timeout);
    final stopwatch = Stopwatch()..start();
    var startingPosition = candidate.state.position;
    var positionAdvanced = false;
    DateTime? readySince;
    while (DateTime.now().isBefore(deadline)) {
      if (request != null && request != _channelSwitchGeneration) return false;
      if (stillValid != null && !stillValid()) return false;
      final state = candidate.state;
      if (state.position < startingPosition) {
        startingPosition = state.position;
        positionAdvanced = false;
      } else if (state.position - startingPosition >=
          const Duration(milliseconds: 250)) {
        positionAdvanced = true;
      }
      final hasVideo = state.tracks.video.any(
        (track) => track.id != 'auto' && track.id != 'no',
      );
      final hasAudio = state.tracks.audio.any(
        (track) => track.id != 'auto' && track.id != 'no',
      );
      final width = state.width ?? 0;
      final height = state.height ?? 0;
      final ready = (extraReady?.call() ?? true) && preparedMediaReady(
        playing: state.playing,
        buffering: state.buffering,
        hasVideoTrack: hasVideo,
        hasAudioTrack: hasAudio,
        width: width,
        height: height,
        advanced: positionAdvanced,
        allowAudioOnly: allowAudioOnly,
      );
      if (requireUltraHd &&
          width > 0 &&
          height > 0 &&
          width < 3000 &&
          height < 1700) {
        AppDiagnostics.instance.log('channel_preload_rejected_resolution', {
          'width': width,
          'height': height,
        });
        return false;
      }
      if (!allowAudioOnly &&
          positionAdvanced &&
          hasAudio &&
          !hasVideo &&
          stopwatch.elapsed >= const Duration(seconds: 5)) {
        AppDiagnostics.instance.log('channel_preload_audio_only', {
          'positionMs': state.position.inMilliseconds,
          'width': width,
          'height': height,
          'videoTracks': state.tracks.video.map((track) => track.id).toList(),
        });
        return false;
      }
      if (state.buffering &&
          !hasAudio &&
          !hasVideo &&
          state.position == Duration.zero &&
          stopwatch.elapsed >= timeout - const Duration(seconds: 5)) {
        AppDiagnostics.instance.log('channel_preload_no_signal');
        return false;
      }
      var enoughCache = minimumCacheSeconds == 0;
      if (ready && !enoughCache) {
        final native = candidate.platform;
        if (native is native_player.NativePlayer) {
          final cache = await native.getProperty('demuxer-cache-duration');
          enoughCache = (double.tryParse(cache) ?? 0) >= minimumCacheSeconds;
        }
      }
      readySince = ready && enoughCache ? (readySince ?? DateTime.now()) : null;
      if (readySince != null &&
          DateTime.now().difference(readySince) >=
              const Duration(milliseconds: 700))
        return true;
      await Future<void>.delayed(const Duration(milliseconds: 300));
    }
    final state = candidate.state;
    AppDiagnostics.instance.log('channel_preload_timeout_state', {
      'playing': state.playing,
      'buffering': state.buffering,
      'positionMs': state.position.inMilliseconds,
      'positionAdvanced': positionAdvanced,
      'videoTracks': state.tracks.video.map((track) => track.id).toList(),
      'audioTracks': state.tracks.audio.map((track) => track.id).toList(),
      'width': state.width,
      'height': state.height,
    });
    return false;
  }

  /// Decodes a discovered route in a separate muted player before import.
  Future<bool> verifyDiscoveredVideoRoute(
    String url, {
    bool requireUltraHd = false,
  }) async {
    await _retirementGuard?.refresh();
    if (!_routeAllowed(url)) return false;
    final candidate = ManagedPlayer(role: 'route_preview',
      configuration: PlayerConfiguration(
        bufferSize: PlaybackMemoryBudget(tablet: Platform.isAndroid).discovery,
        logLevel: MPVLogLevel.warn,
      ),
    );
    try {
      final native = candidate.platform;
      if (native is native_player.NativePlayer) {
        await native.setProperty('mute', 'yes');
        if (Platform.isMacOS) {
          await native.setProperty('audio-buffer', '0.8');
          await native.setProperty('audio-samplerate', '48000');
          await native.setProperty('audio-format', 's16');
        }
      }
      await candidate.setVolume(0);
      _createVideoController(candidate);
      await _openAllowedMedia(candidate, url).timeout(const Duration(seconds: 6));
      return await _waitForPreparedChannel(
        candidate,
        null,
        allowAudioOnly: false,
        requireUltraHd: requireUltraHd,
        stillValid: () => _routeAllowed(url),
      );
    } catch (error) {
      AppDiagnostics.instance.log('discovered_video_probe_failed', {
        'errorType': error.runtimeType.toString(),
      });
      return false;
    } finally {
      try {
        await candidate.dispose().timeout(const Duration(seconds: 2));
      } catch (_) {}
    }
  }

  @visibleForTesting
  static bool preparedMediaReady({
    required bool playing,
    required bool buffering,
    required bool hasVideoTrack,
    required bool hasAudioTrack,
    required int width,
    required int height,
    required bool advanced,
    required bool allowAudioOnly,
  }) =>
      playing && !buffering && advanced &&
      (allowAudioOnly
          ? hasAudioTrack
          : hasVideoTrack && width > 0 && height > 0);

  Future<void> _promotePreparedChannel(
    Player candidate,
    VideoController controller,
    String url, {
    String? channelId,
    String? epgChannelId,
    String? tvgId,
    String? channelName,
    String? vanityName,
    String? originalName,
    List<String>? failoverGroupUrls,
    required bool allowAudioOnly,
    int? selectionRequest,
    bool Function()? stillValid,
  }) async {
    await _retirementGuard?.requireAllowed(url);
    if (stillValid?.call() == false ||
        (selectionRequest != null && selectionRequest != _channelSwitchGeneration)) {
      throw StateError('Preview promotion was superseded');
    }
    if (!identical(candidate, _alternativePreviewPlayer)) {
      await discardAlternativePreview();
    }
    if (stillValid?.call() == false ||
        (selectionRequest != null && selectionRequest != _channelSwitchGeneration)) {
      throw StateError('Preview promotion was superseded');
    }
    await _closeIosMediaForSwitch();
    if (stillValid?.call() == false ||
        (selectionRequest != null && selectionRequest != _channelSwitchGeneration)) {
      throw StateError('Preview promotion was superseded');
    }
    final previous = player;
    final previousVolume = previous.state.volume;
    final generation = ++_playGeneration;
    _qualityCheckTimer?.cancel();
    _videoCheckTimer?.cancel();
    _failoverCheckTimer?.cancel();
    _resetStaticFrameMonitor();
    await _tracksSub?.cancel();
    _tracksSub = null;
    _bufferManager.stop();
    await _bufferTrackSub?.cancel();
    _bufferTrackSub = null;
    _bufferTrackTimer?.cancel();
    _trackingBuffering = false;
    final native = candidate.platform;
    try {
      await _setHandoffVolume(previous, 0)
          .timeout(const Duration(seconds: 2));
    } catch (error) {
      AppDiagnostics.instance.log('previous_player_mute_failed', {
        'error': error.toString(),
      });
    }
    if (stillValid?.call() == false || !_routeAllowed(url) || generation != _playGeneration ||
        (selectionRequest != null && selectionRequest != _channelSwitchGeneration)) {
      if (identical(_player, previous)) {
        await _setHandoffVolume(previous, previousVolume)
            .timeout(const Duration(seconds: 2));
        startBufferTracking();
        _startFailoverMonitor();
      }
      throw StateError('Preview promotion was superseded');
    }
    _player = candidate;
    _videoController = controller;
    _currentUrl = url;
    _healthTracker?.recordAttempt(url);
    _currentChannelId = channelId;
    _currentEpgChannelId = epgChannelId;
    _currentTvgId = tvgId;
    _currentChannelName = channelName;
    _currentVanityName = vanityName;
    _currentOriginalName = originalName;
    _failoverGroupUrls = failoverGroupUrls;
    _allowsAudioOnly = allowAudioOnly;
    _requiresUltraHd = ChannelNameNormalizer.isUltraHd(channelName ?? '') ||
        ChannelNameNormalizer.isUltraHd(originalName ?? '') ||
        ChannelNameNormalizer.isUltraHd(tvgId ?? '');
    _proxyActive = false;
    _failedFailoverUrls.clear();
    _stallDetector.reset();
    _shortBufferDetector.reset();
    _briefFreezeStartedAt = null;
    _alternativeRetryNotBefore = null;
    _isBuffering = false;
    _bufferStartTime = null;
    _failoverRetryNotBefore = null;
    _bindPlayerLogs(candidate);
    activeVideoController.value = controller;
    _activePlayerController.add(candidate);
    if (native is native_player.NativePlayer) {
      try {
        await native.setProperty('mute',
            _qaSilent ? 'yes' : 'no');
      } catch (error) {
        AppDiagnostics.instance.log('prepared_player_unmute_failed', {
          'error': error.toString(),
        });
      }
    }
    unawaited(_streamProxy.stop());
    unawaited(previous.dispose().timeout(const Duration(seconds: 3))
        .catchError((_) {}));
    if (generation != _playGeneration || !identical(_player, candidate)) return;
    unawaited(_bufferManager.applyForStream(url, this).catchError((error) {
      AppDiagnostics.instance.log('prepared_player_buffer_error', {
        'error': error.toString(),
      });
    }));
    AppDiagnostics.instance.updatePlaybackContext(
      channelName: channelName,
      streamUrl: url,
    );
    bufferHistory.fillRange(0, 60, false);
    bufferEventCount = 0;
    bufferingSeconds = 0;
    startBufferTracking();
    _startFailoverMonitor();
    _scheduleAudioCheck(url);
    _scheduleVideoCheck(url, generation);
    _startStaticFrameMonitor(url, generation);
    _scheduleQualityCheck(url, generation);
    _currentUrlController.add(url);
  }

  /// Start playing a stream URL with optional channel metadata for failover.
  Future<void> play(
    String url, {
    String? channelId,
    String? epgChannelId,
    String? tvgId,
    String? channelName,
    String? vanityName,
    String? originalName,
    List<String>? failoverGroupUrls,
    bool allowAudioOnly = false,
  }) async {
    await _closeIosMediaForSwitch();
    final request = ++_channelSwitchGeneration;
    await _retirementGuard?.refresh();
    if (_disposed || request != _channelSwitchGeneration) return;
    if (!_routeAllowed(url)) {
      final remaining = _rankCandidateUrls([
        ...?failoverGroupUrls,
        ...?_alternatives?.getAlternatives(
          channelId: channelId ?? '', epgChannelId: epgChannelId,
          tvgId: tvgId, channelName: channelName, vanityName: vanityName,
          originalName: originalName, excludeUrl: url,
        ),
      ]);
      if (remaining.isEmpty) {
        routeSearchProgress.value = const RouteSearchProgress(
          stage: '线路已永久淘汰，暂无其他候选线路', index: 0, total: 0,
        );
        return;
      }
      url = remaining.first;
      failoverGroupUrls = remaining.skip(1).toList();
    }
    ++_channelSwitchGeneration;
    unawaited(discardPreparedChannel());
    unawaited(discardAlternativePreview());
    routeSearchProgress.value = null;
    _preparingChannelSwitch = false;
    channelSwitching.value = false;
    final playGeneration = ++_playGeneration;
    _failoverRetryNotBefore = null;
    _setFailoverSwitching(false);
    _isBuffering = false;
    _bufferStartTime = null;
    _stallDetector.reset();
    _shortBufferDetector.reset();
    _briefFreezeStartedAt = null;
    _alternativeRetryNotBefore = null;
    _failedFailoverUrls.clear();
    _currentUrl = url;
    _healthTracker?.recordAttempt(url);
    _currentChannelId = channelId;
    _currentEpgChannelId = epgChannelId;
    _currentTvgId = tvgId;
    _currentChannelName = channelName;
    _currentVanityName = vanityName;
    _currentOriginalName = originalName;
    _allowsAudioOnly = allowAudioOnly;
    _requiresUltraHd =
        ChannelNameNormalizer.isUltraHd(channelName ?? '') ||
        ChannelNameNormalizer.isUltraHd(originalName ?? '') ||
        ChannelNameNormalizer.isUltraHd(tvgId ?? '');
    _failoverGroupUrls = failoverGroupUrls;
    AppDiagnostics.instance.updatePlaybackContext(
      channelName: channelName,
      streamUrl: url,
    );
    AppDiagnostics.instance.log('play_requested', {
      'channel': channelName,
      'stream': AppDiagnostics.summarizeStreamUrl(url),
      'alternativeCount': failoverGroupUrls?.length ?? 0,
      'requiresUltraHd': _requiresUltraHd,
      'allowsAudioOnly': _allowsAudioOnly,
    });
    routeSearchProgress.value = RouteSearchProgress(
      stage: '正在准备播放器', index: 0, total: currentCandidateCount,
      active: true,
    );
    _qualityCheckTimer?.cancel();
    _videoCheckTimer?.cancel();
    _resetStaticFrameMonitor();
    final tracksSub = _tracksSub;
    _tracksSub = null;
    await _runPlayStep(
      tracksSub?.cancel() ?? Future<void>.value(),
      generation: playGeneration,
      step: 'cancel_tracks',
      timeout: const Duration(seconds: 1),
      continueOnError: true,
    );
    if (playGeneration != _playGeneration) return;
    _failoverCheckTimer?.cancel();
    await _runPlayStep(
      _disposeWarmPlayer(),
      generation: playGeneration,
      step: 'dispose_warm_player',
      timeout: const Duration(seconds: 3),
      continueOnError: true,
    );
    if (playGeneration != _playGeneration) return;
    _proxyActive = false;
    await _runPlayStep(
      _streamProxy.stop(),
      generation: playGeneration,
      step: 'stop_stream_proxy',
      timeout: const Duration(seconds: 2),
      continueOnError: true,
    );
    if (playGeneration != _playGeneration) return;
    final ready = await _runPlayStep(
      _ensureReady(),
      generation: playGeneration,
      step: 'ensure_player_ready',
      timeout: const Duration(seconds: 4),
    );
    if (!ready) {
      if (playGeneration == _playGeneration) {
        routeSearchProgress.value = RouteSearchProgress(
          stage: '播放器准备失败，请重试', index: 0,
          total: currentCandidateCount,
        );
      }
      return;
    }
    await _runPlayStep(
      _enableVideoOutput(),
      generation: playGeneration,
      step: 'enable_video_output',
      timeout: const Duration(seconds: 1),
      continueOnError: true,
    );
    if (playGeneration != _playGeneration) return;

    routeSearchProgress.value = RouteSearchProgress(
      stage: '正在按当前网络评分选择线路',
      index: 0, total: currentCandidateCount,
      label: '优先高分线路，失败后尝试下一条', active: true,
    );
    final selectedUrl = await _selectInitialStream(url);
    if (playGeneration != _playGeneration) return;
    if (selectedUrl == null) return;
    var activeUrl = selectedUrl;
    _currentUrl = activeUrl;
    routeSearchProgress.value = RouteSearchProgress(
      stage: '正在连接线路', index: 1,
      total: currentCandidateCount, label: routeLabel(activeUrl), active: true,
    );
    AppDiagnostics.instance.updatePlaybackContext(
      channelName: channelName,
      streamUrl: activeUrl,
    );
    AppDiagnostics.instance.log('stream_selected', {
      'channel': channelName,
      'stream': AppDiagnostics.summarizeStreamUrl(activeUrl),
      'changedFromRequested': selectedUrl != url,
    });
    await _runPlayStep(
      _bufferManager.applyForStream(activeUrl, this, monitor: false),
      generation: playGeneration,
      step: 'apply_buffer',
      timeout: const Duration(seconds: 2),
      continueOnError: true,
    );
    if (playGeneration != _playGeneration) return;
    final opened = await _runPlayStep(
      _openAllowedMedia(player, activeUrl),
      generation: playGeneration,
      step: 'open_media',
      timeout: isActionMoviesUk(activeUrl)
            ? const Duration(seconds: 35)
            : const Duration(seconds: 5),
    );
    if (!opened) {
      _failedFailoverUrls.add(activeUrl);
      // The opening step already reported a classified failure.
      if (_getFailoverAlternatives().isNotEmpty) {
        unawaited(_autoFailover());
      } else {
        routeSearchProgress.value = const RouteSearchProgress(
          stage: '线路无法连接，没有其他候选线路', index: 0, total: 0);
        if (_currentChannelName != null) {
          onSourcesExhausted?.call(_currentChannelName!);
        }
      }
      return;
    }
    _bufferManager.monitorForStream(activeUrl, this);
    if (playGeneration != _playGeneration) return;
    await _runPlayStep(
      player.setVolume(100.0),
      generation: playGeneration,
      step: 'set_volume',
      timeout: const Duration(seconds: 2),
      continueOnError: true,
    );
    if (playGeneration != _playGeneration) return;

    if (selectedUrl != url) {
      final ready = await _waitForPlayable(
        selectedUrl,
        timeout: const Duration(seconds: 5),
      );
      if (playGeneration != _playGeneration) return;
      if (!ready) {
        _failedFailoverUrls.add(selectedUrl);
        _healthTracker?.recordStall(selectedUrl);
        activeUrl = url;
        _currentUrl = activeUrl;
        AppDiagnostics.instance.updatePlaybackContext(
          channelName: channelName,
          streamUrl: activeUrl,
        );
        AppDiagnostics.instance.log('selected_stream_rejected', {
          'channel': channelName,
          'rejectedStream': AppDiagnostics.summarizeStreamUrl(selectedUrl),
          'restoredStream': AppDiagnostics.summarizeStreamUrl(activeUrl),
        });
        final restored = await _runPlayStep(
          _openAllowedMedia(player, activeUrl),
          generation: playGeneration,
          step: 'restore_requested_media',
          timeout: isActionMoviesUk(activeUrl)
            ? const Duration(seconds: 35)
            : const Duration(seconds: 5),
        );
        if (!restored) {
          _failedFailoverUrls.add(activeUrl);
          if (_getFailoverAlternatives().isNotEmpty) {
            unawaited(_autoFailover());
          }
          return;
        }
        await _runPlayStep(
          _bufferManager.applyForStream(activeUrl, this),
          generation: playGeneration,
          step: 'restore_requested_buffer',
          timeout: const Duration(seconds: 2),
          continueOnError: true,
        );
        if (playGeneration != _playGeneration) return;
        await _runPlayStep(
          player.setVolume(100.0),
          generation: playGeneration,
          step: 'restore_requested_volume',
          timeout: const Duration(seconds: 2),
          continueOnError: true,
        );
        if (playGeneration != _playGeneration) return;
      }
    }

    // Check for missing audio after a brief delay and retry through
    // ffmpeg proxy if needed (fixes EAC-3 with non-standard codec tags)
    _scheduleAudioCheck(activeUrl);
    _scheduleVideoCheck(activeUrl, playGeneration);
    routeSearchProgress.value = RouteSearchProgress(
      stage: '已连接，正在等待画面', index: 1,
      total: currentCandidateCount, label: routeLabel(activeUrl), active: true,
    );
    _startStaticFrameMonitor(activeUrl, playGeneration);

    // Reset and start buffer tracking for the new stream
    bufferHistory.fillRange(0, 60, false);
    bufferEventCount = 0;
    bufferingSeconds = 0;
    startBufferTracking();
    _startFailoverMonitor();
    _scheduleQualityCheck(activeUrl, playGeneration);
    _currentUrlController.add(activeUrl);
  }

  Future<bool> _runPlayStep(
    Future<void> operation, {
    required int generation,
    required String step,
    required Duration timeout,
    bool continueOnError = false,
  }) async {
    try {
      if (step == 'open_media') {
        await awaitPlaybackOpen(
          operation,
          initialTimeout: timeout,
          preparingSubtitleClock: () => generation == _playGeneration &&
              (Uri.tryParse(_currentUrl ?? '')?.path.endsWith('.m3u8') ?? false) &&
              usesLocalSubtitleAudio,
        );
      } else {
        await operation.timeout(timeout);
      }
    } catch (error, stackTrace) {
      AppDiagnostics.instance.log('play_step_failed', {
        'step': step,
        'timeout': error is TimeoutException,
        'channel': _currentChannelName,
        'stream': _currentUrl == null
            ? null
            : AppDiagnostics.summarizeStreamUrl(_currentUrl!),
        'error': error.toString(),
      });
      if (!continueOnError) {
        if (generation == _playGeneration && _currentUrl != null &&
            (step == 'open_media' || step == 'restore_requested_media')) {
          _healthTracker?.recordPlaybackFailure(_currentUrl!, error);
        }
        AppDiagnostics.instance.recordError('player_$step', error, stackTrace);
        if (error is! TimeoutException &&
            generation == _playGeneration && _currentUrl != null &&
            (step == 'open_media' || step == 'restore_requested_media')) {
          onReviewedPlaybackVerdict?.call(
            _currentChannelId, _currentUrl!, false,
          );
        }
      }
      return continueOnError && generation == _playGeneration;
    }
    return generation == _playGeneration;
  }

  Future<bool> _waitForPlayable(
    String expectedUrl, {
    Duration timeout = const Duration(seconds: 5),
  }) async {
    final stopwatch = Stopwatch()..start();
    var sawBuffering = false;
    var observedPosition = player.state.position;
    var positionAdvanced = false;
    while (stopwatch.elapsed < timeout) {
      if (_currentUrl != expectedUrl || !_routeAllowed(expectedUrl)) return false;
      final buffering = player.state.buffering;
      if (buffering) sawBuffering = true;

      final tracks = player.state.tracks;
      final hasVideo = tracks.video.any(
        (track) => track.id != 'auto' && track.id != 'no',
      );
      final hasAudio = tracks.audio.any(
        (track) => track.id != 'auto' && track.id != 'no',
      );
      final width = player.state.width ?? 0;
      final height = player.state.height ?? 0;
      final hasUsableMedia = isUsablePlaybackMedia(
        hasVideoTrack: hasVideo,
        hasAudioTrack: hasAudio,
        width: width,
        height: height,
        allowAudioOnly: _allowsAudioOnly,
      );
      final rawCache = await getMpvProperty('demuxer-cache-duration');
      final cacheSeconds = double.tryParse(rawCache ?? '') ?? 0.0;
      final currentPosition = player.state.position;
      if (currentPosition < observedPosition) {
        observedPosition = currentPosition;
      } else if (currentPosition - observedPosition >=
          const Duration(milliseconds: 250)) {
        positionAdvanced = true;
      }
      final settled = sawBuffering || stopwatch.elapsedMilliseconds >= 900;
      if (settled &&
          !buffering &&
          hasUsableMedia &&
          (cacheSeconds >= 0.15 || positionAdvanced)) {
        if (_requiresUltraHd && hasVideo && _hasKnownSubUltraHdResolution()) {
          debugPrint(
            '[Failover] Rejected a mislabeled Ultra HD route at '
            '${player.state.width}x${player.state.height}',
          );
          return false;
        }
        return _routeAllowed(expectedUrl);
      }
      await Future<void>.delayed(const Duration(milliseconds: 250));
    }
    return false;
  }

  @visibleForTesting
  static bool isUsableTelevisionVideo({
    required bool hasVideoTrack,
    required int width,
    required int height,
  }) {
    return hasVideoTrack && width > 0 && height > 0;
  }

  @visibleForTesting
  static bool isUsablePlaybackMedia({
    required bool hasVideoTrack,
    required bool hasAudioTrack,
    required int width,
    required int height,
    required bool allowAudioOnly,
  }) {
    return isUsableTelevisionVideo(
          hasVideoTrack: hasVideoTrack,
          width: width,
          height: height,
        ) ||
        (allowAudioOnly && hasAudioTrack);
  }

  Future<void> _enableVideoOutput({bool reload = false}) async {
    final np = player.platform;
    if (np is! native_player.NativePlayer) return;
    await np.setProperty('vid', 'auto');
    if (reload) {
      if (Platform.isIOS) {
        // Some live demuxers expose valid tracks while auto selection remains
        // empty. Recover the active player's single unselected video only.
        // Multiple programmes or video tracks keep the existing selection.
        final raw = await np.getProperty('track-list');
        final tracks = raw.isEmpty ? const [] : jsonDecode(raw) as List;
        final videos = tracks.whereType<Map>().where((track) =>
            track['type'] == 'video' && track['image'] != true &&
            track['albumart'] != true).toList();
        if (videos.length == 1 && videos.single['selected'] != true) {
          final id = videos.single['id'];
          if (id is int && id > 0) {
            await np.setProperty('vid', '$id');
            AppDiagnostics.instance.log('ios_video_track_recovered', {'trackId': id});
          }
        }
      }
      try {
        await np.command(['video-reload']);
      } catch (_) {}
    }
  }

  void _scheduleVideoCheck(
    String expectedUrl,
    int playGeneration, {
    int attempt = 0,
  }) {
    _videoCheckTimer?.cancel();
    _videoCheckTimer = Timer(Duration(seconds: attempt == 0 ? 8 : 4), () async {
      if (playGeneration != _playGeneration || _currentUrl != expectedUrl) {
        return;
      }
      final tracks = player.state.tracks;
      final hasVideoTrack = tracks.video.any(
        (track) => track.id != 'auto' && track.id != 'no',
      );
      final hasAudioTrack = tracks.audio.any(
        (track) => track.id != 'auto' && track.id != 'no',
      );
      final width = player.state.width ?? 0;
      final height = player.state.height ?? 0;
      if (isUsablePlaybackMedia(
        hasVideoTrack: hasVideoTrack,
        hasAudioTrack: hasAudioTrack,
        width: width,
        height: height,
        allowAudioOnly: _allowsAudioOnly,
      )) {
        if (player.state.playing && !player.state.buffering) {
          _recordPlaybackReadyOnce(expectedUrl, playGeneration);
        }
        AppDiagnostics.instance.log(
          hasVideoTrack ? 'video_ready' : 'audio_ready',
          {'channel': _currentChannelName, 'width': width, 'height': height},
        );
        return;
      }

      if (attempt == 0 && hasVideoTrack) {
        try {
          await _enableVideoOutput(
            reload: true,
          ).timeout(const Duration(seconds: 1), onTimeout: () {});
        } catch (error) {
          AppDiagnostics.instance.log('video_reload_failed', {
            'channel': _currentChannelName,
            'error': error.toString(),
          });
        }
      }
      if (attempt < 2) {
        _scheduleVideoCheck(expectedUrl, playGeneration, attempt: attempt + 1);
        return;
      }

      AppDiagnostics.instance.log('video_missing', {
        'channel': _currentChannelName,
        'stream': AppDiagnostics.summarizeStreamUrl(expectedUrl),
        'hasVideoTrack': hasVideoTrack,
        'hasAudioTrack': hasAudioTrack,
        'width': width,
        'height': height,
      });
      _failedFailoverUrls.add(expectedUrl);
      _healthTracker?.recordProbeFailure(expectedUrl);
      onReviewedPlaybackVerdict?.call(_currentChannelId, expectedUrl, false);
      onFailover?.call(
        _allowsAudioOnly ? '当前音频线路无法播放，正在切换其他线路' : '当前线路只有声音，正在切换有画面的线路',
      );
      await _autoFailover();
    });
  }

  bool _hasKnownSubUltraHdResolution() {
    final width = player.state.width ?? 0;
    final height = player.state.height ?? 0;
    if (width <= 0 && height <= 0) return false;
    return !isAcceptableUltraHdMedia(width: width, height: height);
  }

  @visibleForTesting
  static bool isAcceptableUltraHdMedia({
    required int width,
    required int height,
    double? videoBitrate,
  }) {
    if (width > 0 || height > 0) {
      if (width < 3200 && height < 1800) return false;
    }
    if (videoBitrate != null &&
        videoBitrate > 0 &&
        videoBitrate < minimumUltraHdVideoBitrate) {
      return false;
    }
    return true;
  }

  Future<double?> _currentVideoBitrate() async {
    final values = await Future.wait([
      getMpvProperty('video-bitrate'),
      getMpvProperty('demuxer-bitrate'),
    ]);
    final bitrates = values
        .map((value) => double.tryParse(value ?? ''))
        .whereType<double>()
        .where((value) => value > 0)
        .toList();
    if (bitrates.isEmpty) return null;
    return bitrates.reduce((first, second) => first > second ? first : second);
  }

  void _scheduleQualityCheck(
    String expectedUrl,
    int playGeneration, {
    int attempt = 0,
  }) {
    _qualityCheckTimer?.cancel();
    if (!_requiresUltraHd) return;
    _qualityCheckTimer = Timer(const Duration(seconds: 3), () async {
      if (playGeneration != _playGeneration || _currentUrl != expectedUrl) {
        return;
      }
      final width = player.state.width ?? 0;
      final height = player.state.height ?? 0;
      if (width <= 0 && height <= 0) {
        if (attempt < 2) {
          _scheduleQualityCheck(
            expectedUrl,
            playGeneration,
            attempt: attempt + 1,
          );
        }
        return;
      }
      final videoBitrate = await _currentVideoBitrate();
      if (playGeneration != _playGeneration || _currentUrl != expectedUrl) {
        return;
      }
      if (isAcceptableUltraHdMedia(
        width: width,
        height: height,
        videoBitrate: videoBitrate,
      )) {
        return;
      }

      debugPrint(
        '[Failover] $expectedUrl advertised Ultra HD but decoded at '
        '${width}x$height and ${videoBitrate ?? 0} bit/s',
      );
      _failedFailoverUrls.add(expectedUrl);
      _healthTracker?.recordProbeFailure(expectedUrl);
      onFailover?.call('检测到低清或低码率4K线路，正在寻找高清晰度线路');
      await _autoFailover();
    });
  }

  /// Open the best known route without fetching competing media streams.
  /// Actual decoding and the existing failure monitor validate it, in order.
  Future<String?> _selectInitialStream(String originalUrl) async {
    final generation = _playGeneration;
    return selectInitialRoute(
      [originalUrl, ..._getFailoverAlternatives()],
      prepare: (urls) async => _healthTracker?.prepare(urls),
      score: (url) => _healthTracker?.getScore(url) ?? .5,
      isCurrent: () => generation == _playGeneration && !_disposed,
      allowed: _routeAllowed,
    );
  }

  @visibleForTesting
  static Future<String?> selectInitialRoute(
    Iterable<String> urls, {
    required Future<void> Function(Iterable<String>) prepare,
    required double Function(String) score,
    required bool Function() isCurrent,
    required bool Function(String) allowed,
  }) async {
    final candidates = urls.toList();
    try {
      await prepare(candidates);
    } catch (_) {
      // Retain cached current-network ordering when the advisory API fails.
    }
    if (!isCurrent()) return null;
    final ranked = prioritizeCandidateUrls(candidates.where(allowed), score);
    return ranked.firstOrNull;
  }

  @visibleForTesting
  static bool looksLikeMediaPrefix(List<int> bytes) {
    if (bytes.isEmpty) return false;
    final text = String.fromCharCodes(bytes.take(16));
    if (text.startsWith('#EXTM3U') || text.startsWith('<?xml') ||
        text.startsWith('<MPD') || text.startsWith('FLV') ||
        text.startsWith('ID3') || text.startsWith('OggS')) return true;
    if (bytes[0] == 0x47) return true;
    if (bytes.length >= 8 &&
        String.fromCharCodes(bytes.skip(4).take(4)) == 'ftyp') return true;
    return bytes.length >= 2 && bytes[0] == 0xff &&
        (bytes[1] & 0xf0) == 0xf0;
  }

  /// Check audio tracks after playback starts; retry through ffmpeg proxy
  /// if no real audio tracks are detected.
  void _scheduleAudioCheck(String originalUrl) {
    _tracksSub?.cancel();
    // Allow live streams time to establish video before considering a proxy.
    _tracksSub =
        Stream<void>.fromFuture(
          Future<void>.delayed(const Duration(seconds: 8)),
        ).asyncMap((_) => player.state.tracks).listen((tracks) {
          _tracksSub?.cancel();
          if (_proxyActive || _currentUrl != originalUrl) return;

          final hasVideo = tracks.video.any(
            (track) => track.id != 'auto' && track.id != 'no',
          );
          if (!_allowsAudioOnly &&
              (!hasVideo || player.state.buffering || !player.state.playing)) {
            return;
          }

          final realAudio = tracks.audio
              .where((a) => a.id != 'auto' && a.id != 'no')
              .length;
          if (realAudio > 0) {
            debugPrint('[Player] Audio OK: $realAudio tracks detected');
            return;
          }

          // No real audio detected — try ffmpeg proxy
          debugPrint(
            '[Player] No audio tracks after video started, trying ffmpeg proxy for $originalUrl',
          );
          _retryWithProxy(originalUrl);
        });
  }

  /// Re-open the stream through the local ffmpeg proxy.
  Future<void> _retryWithProxy(String originalUrl) async {
    if (_proxyActive) return; // Avoid recursive retry
    await _retirementGuard?.requireAllowed(originalUrl);
    final playGeneration = _playGeneration;
    final proxyUrl = await _streamProxy.start(originalUrl);
    if (proxyUrl == null) {
      debugPrint('[Player] ffmpeg proxy unavailable, keeping direct playback');
      return;
    }
    // Verify the stream URL hasn't changed while we were starting the proxy
    if (playGeneration != _playGeneration || _currentUrl != originalUrl) {
      await _streamProxy.stop();
      return;
    }
    _proxyActive = true;
    debugPrint('[Player] Switching to proxied stream: $proxyUrl');
    await _enableVideoOutput();
    if (playGeneration != _playGeneration || _currentUrl != originalUrl) {
      await _streamProxy.stop();
      return;
    }
    await _openAllowedMedia(player, proxyUrl, originalUrl: originalUrl);
    if (playGeneration != _playGeneration || _currentUrl != originalUrl) {
      if (_currentUrl == originalUrl) await player.stop();
      await _streamProxy.stop();
      return;
    }
    _currentUrlController.add(originalUrl);
    await _bufferManager.applyForStream(originalUrl, this);
    await player.setVolume(100.0);
  }

  /// Whether audio tracks are available on the current stream.
  Stream<bool> get hasAudioStream =>
      player.stream.tracks.map((t) => t.audio.length > 1);

  /// Number of audio tracks.
  Stream<int> get audioTrackCountStream =>
      player.stream.tracks.map((t) => t.audio.length);

  /// Stop playback.
  Future<void> stop() async {
    await _closeIosMediaForSwitch();
    ++_channelSwitchGeneration;
    ++_playGeneration;
    _currentUrl = null;
    routeSearchProgress.value = null;
    if (!_currentUrlController.isClosed) _currentUrlController.add(null);
    _preparingChannelSwitch = false;
    channelSwitching.value = false;
    _setFailoverSwitching(false);
    _failoverRetryNotBefore = null;
    _stallDetector.reset();
    _shortBufferDetector.reset();
    _briefFreezeStartedAt = null;
    _alternativeRetryNotBefore = null;
    _bufferManager.stop();
    _qualityCheckTimer?.cancel();
    _videoCheckTimer?.cancel();
    _failoverCheckTimer?.cancel();
    _resetStaticFrameMonitor();
    await _tracksSub?.cancel();
    _tracksSub = null;
    await player.stop();
    await discardPreparedChannel();
    await discardAlternativePreview();
    await _disposeWarmPlayer();
    await _streamProxy.stop();
    _proxyActive = false;
    AppDiagnostics.instance.log('playback_stopped', {
      'channel': _currentChannelName,
    });
    AppDiagnostics.instance.updatePlaybackContext();
  }

  bool _nativeMediaActive = false;
  int _nativeMediaSerial = 0;
  Future<void> _closeIosMediaForSwitch() async {
    if (!_nativeMediaActive) return;
    ++_nativeMediaSerial;
    await IosNativeMedia.channel.invokeMethod<void>('closePlayer');
    _nativeMediaActive = false;
    await syncLocalCastMute(castService?.isCasting == true);
  }

  /// Give the system player sole audio ownership until its session ends.
  Future<String?> presentIosPlayer() async {
    if (!Platform.isIOS || _nativeMediaActive || _currentUrl == null) {
      return null;
    }
    if (_failoverSwitching || channelSwitching.value) {
      return '系统播放器未能打开此线路';
    }
    final url = _currentUrl!;
    final channel = _currentChannelId;
    final generation = _playGeneration;
    final nativeSerial = ++_nativeMediaSerial;
    final original = player;
    bool ownsPlayer() => nativeSerial == _nativeMediaSerial &&
      generation == _playGeneration && !_disposed && identical(_player, original);
    final wasPlaying = original.state.playing;
    final position = original.state.position;
    final live = iosNeedsLiveReopen(url, original.state.duration);
    // AVPlayer has no public arbitrary HTTP-header option. Preserve provider
    // headers through the existing resource gateway when they are required.
    final nativeUrl = ServerEgress.mediaHeaders(url).isEmpty
        ? ServerEgress.mediaUrl(url)
        : ServerEgress.resourceUri(url, 'media').toString();
    _nativeMediaActive = true;
    Map<String, dynamic>? state;
    String? error;
    try {
      final wasMuted = await getMpvProperty('mute') == 'yes';
      if (!ownsPlayer()) return null;
      await syncLocalCastMute(castService?.isCasting == true);
      if (!ownsPlayer()) return null;
      await original.pause();
      if (!ownsPlayer()) return null;
      state = await IosNativeMedia.channel
          .invokeMapMethod<String, dynamic>('presentPlayer', {
            'url': nativeUrl,
            'position': position.inMilliseconds / 1000,
            'live': live,
            'muted': wasMuted || original.state.volume == 0,
            'qaSilent':
                kDebugMode && const bool.fromEnvironment('BOBTV_QA_SILENT'),
          });
      AppDiagnostics.instance.log('ios_native_session_ended', {
        'playing': state?['playing'], 'position': state?['position'],
        'error': state?['error'] != null,
      });
      error = state?['error'] as String?;
    } on Object {
      error = '系统播放器未能打开此线路';
    } finally {
      try {
        // Closing PiP in the background must never start a second audio player.
        while (nativeSerial == _nativeMediaSerial &&
            !_disposed &&
            _currentUrl == url &&
            _playGeneration == generation &&
            WidgetsBinding.instance.lifecycleState !=
                AppLifecycleState.resumed) {
          await Future<void>.delayed(const Duration(milliseconds: 200));
        }
        if (nativeSerial == _nativeMediaSerial &&
            !_disposed &&
            _currentUrl == url &&
            _currentChannelId == channel &&
            _playGeneration == generation &&
            identical(player, original)) {
          _nativeMediaActive = false;
          await syncLocalCastMute(castService?.isCasting == true);
          final resume = error != null ? wasPlaying : state?['playing'] == true;
          if (live) {
            await play(
              url,
              channelId: channel,
              epgChannelId: _currentEpgChannelId,
              tvgId: _currentTvgId,
              channelName: _currentChannelName,
              vanityName: _currentVanityName,
              originalName: _currentOriginalName,
              failoverGroupUrls: _failoverGroupUrls,
              allowAudioOnly: _allowsAudioOnly,
            );
          } else {
            final seconds = state?['position'] as num?;
            await player.seek(
              seconds == null
                  ? position
                  : Duration(milliseconds: (seconds * 1000).round()),
            );
          }
          if (resume) {
            await this.resume();
          } else {
            await pause();
          }
        }
      } on Object catch (restoreError, stack) {
        AppDiagnostics.instance.recordError(
          'ios_native_restore',
          restoreError,
          stack,
        );
        error ??= '系统播放器未能打开此线路';
      } finally {
        if (nativeSerial == _nativeMediaSerial) {
          _nativeMediaActive = false;
          await syncLocalCastMute(castService?.isCasting == true);
        }
      }
    }
    return error;
  }

  /// Pause playback.
  Future<void> pause() async {
    if (castService?.isCasting == true) unawaited(castService!.pause());
    await player.pause();
  }

  /// Resume playback.
  Future<void> resume() async {
    if (_currentUrl == null) return;
    await _retirementGuard?.requireAllowed(_currentUrl!);
    if (castService?.isCasting == true) unawaited(castService!.resume());
    await player.play();
  }

  /// Set volume (0.0 - 100.0).
  Future<void> setVolume(double volume) async {
    if (castService?.isCasting == true)
      unawaited(castService!.setVolume(volume.round()));
    await player.setVolume(volume.clamp(0.0, 100.0));
  }

  /// Stream of buffering state changes.
  Stream<bool> get bufferingStream => player.stream.buffering;

  /// Stream of playback position.
  Stream<Duration> get positionStream => player.stream.position;

  /// Stream of duration.
  Stream<Duration> get durationStream => player.stream.duration;

  /// Stream of whether playback is playing.
  Stream<bool> get playingStream => player.stream.playing;

  /// Check if buffer stall exceeds threshold (for failover trigger).
  bool get shouldFailover {
    if (_nativeMediaActive) return false;
    if (!_isBuffering || _bufferStartTime == null) return false;
    return DateTime.now().difference(_bufferStartTime!) > bufferStallThreshold;
  }

  /// Called when buffering state changes — used by failover engine.
  void onBufferingChanged(bool buffering) {
    if (buffering && !_isBuffering) {
      _isBuffering = true;
      _bufferStartTime = DateTime.now();
      _bufferLogStart = _bufferStartTime;
      AppDiagnostics.instance.log('buffering_started', {
        'channel': _currentChannelName,
        'stream': _currentUrl == null
            ? null
            : AppDiagnostics.summarizeStreamUrl(_currentUrl!),
      });
    } else if (!buffering) {
      if (_isBuffering) {
        final recoveredAt = DateTime.now();
        final duration = _bufferStartTime == null
            ? Duration.zero : recoveredAt.difference(_bufferStartTime!);
        AppDiagnostics.instance.log('buffering_ended', {
          'channel': _currentChannelName,
          'durationMs': _bufferLogStart == null
              ? null
              : DateTime.now().difference(_bufferLogStart!).inMilliseconds,
        });
        if (_shortBufferDetector.addRecoveredBuffer(
                recoveredAt, duration)) {
          _startAlternativePreviewIfNeeded();
        }
      }
      _isBuffering = false;
      _bufferStartTime = null;
      _bufferLogStart = null;
    }
  }

  /// Read an mpv property from the underlying native player.
  /// Returns null if unavailable (e.g. on web or before player init).
  Future<String?> getMpvProperty(String name) async {
    final np = player.platform;
    if (np is native_player.NativePlayer) {
      try {
        return await np.getProperty(name);
      } catch (_) {
        return null;
      }
    }
    return null;
  }

  /// Take a screenshot via mpv's screenshot-to-file command.
  Future<String?> takeScreenshot(String path) async {
    final np = player.platform;
    if (np is native_player.NativePlayer) {
      try {
        await np.setProperty('screenshot-format', 'png');
        await np.command(['screenshot-to-file', path, 'video']);
        return path;
      } catch (_) {
        return null;
      }
    }
    return null;
  }

  void _resetStaticFrameMonitor() {
    _staticFrameTimer?.cancel();
    _staticFrameTimer = null;
    _lowMotionFrames = LowMotionFrameSequence();
    _staticFrameSampleBusy = false;
  }

  void _startStaticFrameMonitor(String expectedUrl, int playGeneration) {
    _resetStaticFrameMonitor();
    _staticFrameTimer = Timer.periodic(const Duration(seconds: 15), (_) async {
      if (_staticFrameSampleBusy) return;
      if (playGeneration != _playGeneration || _currentUrl != expectedUrl) {
        _resetStaticFrameMonitor();
        return;
      }
      if (!player.state.playing || player.state.buffering) return;
      final width = player.state.width ?? 0;
      final height = player.state.height ?? 0;
      if (width <= 0 || height <= 0) return;
      _staticFrameSampleBusy = true;
      try {
        final pixels = await player.screenshot(format: null);
        if (playGeneration != _playGeneration || _currentUrl != expectedUrl) {
          return;
        }
        if (pixels == null || pixels.isEmpty) return;
        final fingerprint = frameFingerprint(pixels, width, height);
        if (!_lowMotionFrames.add(fingerprint)) return;

        _staticFrameTimer?.cancel();
        _staticFrameTimer = null;
        // A countdown, test card, or still broadcast may make normal progress
        // with nearly identical frames. This observation is diagnostic only.
        AppDiagnostics.instance.log('low_motion_frame_observed', {
          'channel': _currentChannelName,
          'stream': AppDiagnostics.summarizeStreamUrl(expectedUrl),
          'sampleSeconds': 60,
        });
      } catch (error, stackTrace) {
        AppDiagnostics.instance.recordError(
          'static_frame_monitor',
          error,
          stackTrace,
        );
      } finally {
        _staticFrameSampleBusy = false;
      }
    });
  }

  @visibleForTesting
  static List<int> frameFingerprint(Uint8List bgra, int width, int height) {
    if (width <= 0 || height <= 0 || bgra.length < height * 4) return const [];
    final stride = bgra.length ~/ height;
    if (stride < width * 4) return const [];
    const columns = 16;
    const rows = 10;
    final result = <int>[];
    for (var row = 0; row < rows; row++) {
      final y = ((row + 0.5) * height / rows).floor().clamp(0, height - 1);
      for (var column = 0; column < columns; column++) {
        final x = ((column + 0.5) * width / columns).floor().clamp(
          0,
          width - 1,
        );
        final offset = y * stride + x * 4;
        final blue = bgra[offset];
        final green = bgra[offset + 1];
        final red = bgra[offset + 2];
        result.add((red * 30 + green * 59 + blue * 11) ~/ 100);
      }
    }
    return result;
  }

  @visibleForTesting
  static bool framesAreNearlyIdentical(List<int> first, List<int> second) {
    if (first.isEmpty || first.length != second.length) return false;
    var totalDifference = 0;
    var changedCells = 0;
    for (var index = 0; index < first.length; index++) {
      final difference = (first[index] - second[index]).abs();
      totalDifference += difference;
      if (difference > 6) changedCells++;
    }
    final meanDifference = totalDifference / first.length;
    return meanDifference <= 2.5 && changedCells <= first.length * 0.08;
  }

  /// Current adaptive buffer manager for UI access.
  AdaptiveBufferManager get bufferManager => _bufferManager;

  /// Start tracking buffer events and accumulating buffering time.
  void startBufferTracking() {
    if (_trackingBuffering) return;
    _trackingBuffering = true;

    _bufferTrackSub?.cancel();
    _bufferTrackSub = player.stream.buffering.listen((isBuffering) {
      bufferHistory.removeAt(0);
      bufferHistory.add(isBuffering);
      if (isBuffering && !_isBuffering) bufferEventCount++;
      onBufferingChanged(isBuffering);
    });

    _bufferTrackTimer?.cancel();
    _bufferTrackTimer = Timer.periodic(const Duration(seconds: 1), (_) {
      if (player.state.buffering) bufferingSeconds++;
    });
  }

  void _startAlternativePreviewIfNeeded() {
    if (!(Platform.isWindows || Platform.isMacOS) ||
        _currentUrl == null || _allowsAudioOnly ||
        _preparingChannelSwitch ||
        _autoFailoverInProgress || alternativePreviewState.value != null) {
      return;
    }
    final retryAt = _alternativeRetryNotBefore;
    if (retryAt != null && DateTime.now().isBefore(retryAt)) return;
    final candidates = _getFailoverAlternatives()
        .where((url) => !_alternativeTriedUrls.contains(url)).toList();
    if (candidates.isEmpty) {
      _alternativeTriedUrls.clear();
      _alternativeRetryNotBefore = DateTime.now().add(
          const Duration(minutes: 2));
      return;
    }
    final generation = ++_alternativePreviewGeneration;
    final playGeneration = _playGeneration;
    final mainUrl = _currentUrl!;
    alternativePreviewState.value = AlternativePreviewState(
      stage: '正在寻找备用线路', index: 0, total: candidates.length,
    );
    unawaited(_searchAlternativePreview(
      candidates, generation, playGeneration, mainUrl,
    ));
  }

  Future<void> _searchAlternativePreview(List<String> candidates,
      int generation, int playGeneration, String mainUrl) async {
    bool valid() => generation == _alternativePreviewGeneration &&
        playGeneration == _playGeneration && _currentUrl == mainUrl;
    await _disposeWarmPlayer();
    if (!valid()) return;
    for (var index = 0; index < candidates.length; index++) {
      if (!valid()) return;
      final url = candidates[index];
      if (!_routeAllowed(url)) continue;
      _alternativePreviewUrl = url;
      _alternativeTriedUrls.add(url);
      alternativePreviewState.value = AlternativePreviewState(
        stage: '正在尝试备用线路', index: index + 1,
        total: candidates.length,
      );
      final candidate = ManagedPlayer(role: 'replacement', configuration: const PlayerConfiguration(
        bufferSize: 32 * 1024 * 1024,
        logLevel: MPVLogLevel.warn,
      ));
      _alternativePreviewPlayer = candidate;
      var keepPlayer = false;
      try {
        final native = candidate.platform;
        if (native is native_player.NativePlayer) {
          await native.setProperty('mute', 'yes');
          if (Platform.isMacOS) {
            await native.setProperty('audio-buffer', '0.8');
            await native.setProperty('audio-samplerate', '48000');
            await native.setProperty('audio-format', 's16');
          }
        }
        await candidate.setVolume(0);
        final controller = _createVideoController(candidate);
        await _openAllowedMedia(candidate, url).timeout(const Duration(seconds: 6));
        final ready = await _waitForPreparedChannel(
          candidate, null,
          allowAudioOnly: false,
          requireUltraHd: _requiresUltraHd,
          stillValid: () => valid() && _routeAllowed(url),
        );
        if (ready && valid() && _routeAllowed(url) &&
            await _waitForStableAlternative(candidate, () => valid() && _routeAllowed(url))) {
          if (!valid()) return;
          _alternativePreviewUrl = url;
          _healthTracker?.recordPlaybackSuccess(url);
          alternativePreviewState.value = AlternativePreviewState(
            stage: '备用线路已稳定', index: index + 1,
            total: candidates.length, controller: controller,
          );
          keepPlayer = true;
          _monitorAlternativePreview(candidate, generation, playGeneration,
              mainUrl);
          AppDiagnostics.instance.log('alternative_preview_ready', {
            'channel': _currentChannelName,
            'stream': AppDiagnostics.summarizeStreamUrl(url),
            'attempt': index + 1,
          });
          return;
        }
      } catch (error) {
        AppDiagnostics.instance.log('alternative_preview_candidate_failed', {
          'stream': AppDiagnostics.summarizeStreamUrl(url),
          'errorType': error.runtimeType.toString(),
        });
      } finally {
        if (!keepPlayer) {
          if (identical(_alternativePreviewPlayer, candidate)) {
            _alternativePreviewPlayer = null;
            _alternativePreviewUrl = null;
          }
          try {
            await candidate.dispose().timeout(const Duration(seconds: 2));
          } catch (_) {}
          if (valid()) _healthTracker?.recordProbeFailure(url);
        }
      }
    }
    if (!valid()) return;
    _alternativeTriedUrls.clear();
    _alternativeRetryNotBefore = DateTime.now().add(
        const Duration(minutes: 2));
    alternativePreviewState.value = AlternativePreviewState(
      stage: '暂未找到稳定备用线路',
      index: candidates.length, total: candidates.length,
    );
    Timer(const Duration(seconds: 8), () {
      if (valid() && alternativePreviewState.value?.controller == null) {
        alternativePreviewState.value = null;
      }
    });
  }

  Future<bool> _waitForStableAlternative(
      Player candidate, bool Function() valid) async {
    final deadline = DateTime.now().add(const Duration(seconds: 14));
    DateTime? stableSince;
    Duration? startingPosition;
    while (DateTime.now().isBefore(deadline)) {
      if (!valid()) return false;
      final state = candidate.state;
      if (state.playing && !state.buffering) {
        stableSince ??= DateTime.now();
        startingPosition ??= state.position;
        if (DateTime.now().difference(stableSince) >=
                const Duration(seconds: 6) &&
            state.position - startingPosition >= const Duration(seconds: 3)) {
          return true;
        }
      } else {
        stableSince = null;
        startingPosition = null;
      }
      await Future<void>.delayed(const Duration(milliseconds: 500));
    }
    return false;
  }

  void _monitorAlternativePreview(Player candidate, int generation,
      int playGeneration, String mainUrl) {
    _alternativePreviewMonitor?.cancel();
    var unhealthySamples = 0;
    var previousPosition = candidate.state.position;
    _alternativePreviewMonitor = Timer.periodic(const Duration(seconds: 2),
        (_) async {
      if (generation != _alternativePreviewGeneration ||
          playGeneration != _playGeneration || _currentUrl != mainUrl) {
        _alternativePreviewMonitor?.cancel();
        return;
      }
      final state = candidate.state;
      final advancing = state.position - previousPosition >=
          const Duration(milliseconds: 300);
      previousPosition = state.position;
      unhealthySamples = state.playing && !state.buffering && advancing
          ? 0 : unhealthySamples + 1;
      if (unhealthySamples < 4) return;
      final alternativeUrl = _alternativePreviewUrl;
      if (alternativeUrl != null) {
        _healthTracker?.recordStall(alternativeUrl);
      }
      await discardAlternativePreview(resetTried: false);
      _startAlternativePreviewIfNeeded();
    });
  }

  Future<void> discardAlternativePreview({bool resetTried = true}) async {
    ++_alternativePreviewGeneration;
    _alternativePreviewMonitor?.cancel();
    _alternativePreviewMonitor = null;
    final candidate = _alternativePreviewPlayer;
    _alternativePreviewPlayer = null;
    _alternativePreviewUrl = null;
    alternativePreviewState.value = null;
    if (resetTried) _alternativeTriedUrls.clear();
    try {
      await candidate?.dispose().timeout(const Duration(seconds: 2));
    } catch (_) {}
  }

  Future<void> dismissAlternativePreview() async {
    _alternativeRetryNotBefore = DateTime.now().add(
        const Duration(minutes: 5));
    await discardAlternativePreview();
  }

  Future<bool> commitAlternativePreview() async {
    final candidate = _alternativePreviewPlayer;
    final controller = alternativePreviewState.value?.controller;
    final url = _alternativePreviewUrl;
    if (candidate == null || controller == null || url == null ||
        !candidate.state.playing || candidate.state.buffering) return false;
    await _retirementGuard?.refresh();
    if (!_routeAllowed(url)) {
      await discardAlternativePreview();
      return false;
    }
    final playGeneration = _playGeneration;
    final mainUrl = _currentUrl;
    ++_alternativePreviewGeneration;
    _alternativePreviewMonitor?.cancel();
    _alternativePreviewMonitor = null;
    _alternativePreviewPlayer = null;
    _alternativePreviewUrl = null;
    alternativePreviewState.value = null;
    _alternativeTriedUrls.clear();
    ++_channelSwitchGeneration;
    await discardPreparedChannel(invalidateRequest: false);
    await _disposeWarmPlayer();
    if (playGeneration != _playGeneration || _currentUrl != mainUrl) {
      unawaited(candidate.dispose());
      return false;
    }
    try {
      await candidate.setVolume(player.state.volume).timeout(
          const Duration(seconds: 2));
      await _promotePreparedChannel(
        candidate, controller, url,
        channelId: _currentChannelId,
        epgChannelId: _currentEpgChannelId,
        tvgId: _currentTvgId,
        channelName: _currentChannelName,
        vanityName: _currentVanityName,
        originalName: _currentOriginalName,
        failoverGroupUrls: _failoverGroupUrls,
        allowAudioOnly: _allowsAudioOnly,
      );
      _recordPlaybackReadyOnce(url, _playGeneration, alreadyCredited: true);
      return true;
    } catch (error) {
      AppDiagnostics.instance.log('alternative_preview_commit_failed', {
        'errorType': error.runtimeType.toString(),
      });
      if (!identical(_player, candidate)) unawaited(candidate.dispose());
      return false;
    }
  }

  // ── Auto-failover monitor ──────────────────────────────────────────────

  void _startFailoverMonitor() {
    _failoverCheckTimer?.cancel();
    _stallDetector.reset();
    _failoverMonitorBusy = false;
    _failoverCheckTimer = Timer.periodic(const Duration(seconds: 2), (_) async {
      if (_preparingChannelSwitch) return;
      if (_failoverMonitorBusy) return;
      final monitoredUrl = _currentUrl;
      if (monitoredUrl == null) return;
      final monitorGeneration = _playGeneration;
      final retryNotBefore = _failoverRetryNotBefore;
      if (retryNotBefore != null && DateTime.now().isBefore(retryNotBefore)) {
        return;
      }
      if (_alternatives == null &&
          (_failoverGroupUrls == null || _failoverGroupUrls!.isEmpty)) {
        return;
      }

      _failoverMonitorBusy = true;
      try {
        final raw = await getMpvProperty('demuxer-cache-duration');
        if (monitorGeneration != _playGeneration ||
            _currentUrl != monitoredUrl) return;
        final cacheSecs = double.tryParse(raw ?? '');
        if (cacheSecs != null) {
          _healthTracker?.recordBufferSample(monitoredUrl, cacheSecs);
        }

        final state = _stallDetector.add(
          PlaybackHealthSample(
            position: player.state.position,
            cacheSeconds: cacheSecs,
            buffering: player.state.buffering,
            playing: player.state.playing,
          ),
        );

        if (player.state.buffering) {
          _briefFreezeStartedAt = null;
        } else if (state.noProgressSamples >= 2) {
          _briefFreezeStartedAt ??= DateTime.now();
        } else if (state.noProgressSamples == 0 &&
            _briefFreezeStartedAt != null) {
          final recoveredAt = DateTime.now();
          final duration = recoveredAt.difference(_briefFreezeStartedAt!);
          _briefFreezeStartedAt = null;
          if (_shortBufferDetector.addRecoveredBuffer(
              recoveredAt, duration)) {
            _startAlternativePreviewIfNeeded();
          }
        }

        if (_getFailoverAlternatives().isEmpty) return;

        if (state.shouldWarmAlternative && !_warmReady && _warmPlayer == null &&
            alternativePreviewState.value == null) {
          await _startWarmPreload();
        }
        if (state.shouldFailover) {
          _healthTracker?.recordStall(monitoredUrl);
          await _autoFailover();
        } else if (state.healthy && _warmPlayer != null && !_warmReady) {
          await _disposeWarmPlayer();
        }
      } finally {
        _failoverMonitorBusy = false;
      }
    });
  }

  /// Get failover alternative URLs, preferring manual group URLs over auto-detected.
  List<String> _getFailoverAlternatives({bool includePreviouslyFailed = false}) {
    if (_currentUrl == null) return [];

    final results = <String>[];
    final seen = <String>{
      canonicalRouteUrl(_currentUrl!),
      if (!includePreviouslyFailed) ..._failedFailoverUrls.map(canonicalRouteUrl),
    };

    void addUrls(Iterable<String> urls) {
      for (final url in urls) {
        if (url.isNotEmpty &&
            !(_transferredRouteExclusions[_transferScope]?.contains(canonicalRouteUrl(url)) ?? false) &&
            !_manuallyRejectedUrls.contains(canonicalRouteUrl(url)) &&
            _routeAllowed(url) &&
            seen.add(canonicalRouteUrl(url))) {
          results.add(url);
        }
      }
    }

    // Keep manually supplied and screen-discovered alternatives first.
    if (_failoverGroupUrls != null && _failoverGroupUrls!.isNotEmpty) {
      addUrls(_failoverGroupUrls!);
    }

    // Merge the complete database index instead of replacing it.
    if (_alternatives != null) {
      addUrls(
        _alternatives!.getAlternatives(
          channelId: _currentChannelId ?? '',
          epgChannelId: _currentEpgChannelId,
          tvgId: _currentTvgId,
          channelName: _currentChannelName,
          vanityName: _currentVanityName,
          originalName: _currentOriginalName,
          excludeUrl: _currentUrl!,
        ),
      );
    }
    return _rankCandidateUrls(results);
  }

  List<String> _rankCandidateUrls(
    Iterable<String> urls, {
    String? preferredUrl,
  }) => prioritizeCandidateUrls(
    urls.where(_routeAllowed),
    (url) => _healthTracker?.getScore(url) ?? 0.5,
    preferredUrl: preferredUrl,
  );

  @visibleForTesting
  static List<String> prioritizeCandidateUrls(
    Iterable<String> urls,
    double Function(String url) score, {
    String? preferredUrl,
  }) {
    final distinct = urls.where((url) => url.isNotEmpty)
        .map(canonicalRouteUrl).toSet().toList();
    if (preferredUrl != null) preferredUrl = canonicalRouteUrl(preferredUrl);
    final order = {for (var i = 0; i < distinct.length; i++) distinct[i]: i};
    final scores = {for (final url in distinct) url: score(url)};
    distinct.sort((left, right) {
      if (left == preferredUrl) return -1;
      if (right == preferredUrl) return 1;
      final byScore = scores[right]!.compareTo(scores[left]!);
      return byScore != 0
          ? byScore
          : order[left]!.compareTo(order[right]!);
    });
    return distinct;
  }

  /// Start pre-buffering the best alternative stream in a hidden player.
  Future<void> _startWarmPreload() async {
    if (_currentUrl == null) return;
    if (_warmPlayer != null || _warmSetupFuture != null) return;

    final alts = _getFailoverAlternatives();
    if (alts.isEmpty) return;

    final warmUrl = alts.first;
    debugPrint('[Failover] Warm pre-buffering: $warmUrl');
    _warmUrl = warmUrl;
    _warmReady = false;

    final generation = ++_warmGeneration;
    final warmPlayer = ManagedPlayer(role: 'warm_failover',
      configuration: PlayerConfiguration(
        bufferSize: PlaybackMemoryBudget(tablet: Platform.isAndroid).warm,
        logLevel: MPVLogLevel.warn,
      ),
    );
    _warmPlayer = warmPlayer;

    // Configure warm player: muted, with loudnorm, no video output
    // Listen for buffering state — when it stops buffering, stream is ready
    await _warmBufferSub?.cancel();
    var openStarted = false;
    var sawBuffering = false;
    _warmBufferSub = warmPlayer.stream.buffering.listen((buffering) {
      if (_warmGeneration != generation || _warmPlayer != warmPlayer) return;
      if (!openStarted) return;
      if (buffering) {
        sawBuffering = true;
        return;
      }
      if (sawBuffering) {
        _warmReady = true;
        _warmTimeoutTimer?.cancel();
        debugPrint('[Failover] Warm player ready: $_warmUrl');
      }
    });

    Future<void> configureAndOpen() async {
      final np = warmPlayer.platform;
      if (np is native_player.NativePlayer) {
        await np.setProperty('vid', 'no'); // disable video decoding
        if (_warmGeneration != generation) return;
        if (Platform.isMacOS) {
          await np.setProperty('audio-buffer', '0.8');
          await np.setProperty('audio-samplerate', '48000');
          await np.setProperty('audio-format', 's16');
          if (_warmGeneration != generation) return;
          await np.setProperty('audio-normalize-downmix', 'no');
          if (_warmGeneration != generation) return;
          await np.setProperty('af', '');
        } else {
          await np.setProperty('audio-channels', 'stereo');
          if (_warmGeneration != generation) return;
          await np.setProperty('audio-normalize-downmix', 'yes');
          if (_warmGeneration != generation) return;
          await np.setProperty(
          'af', Platform.isAndroid ? '' : 'loudnorm=I=-14:TP=-1:LRA=13',
        );
        }
        if (_warmGeneration != generation) return;
        await np.setProperty('volume', '0'); // silent
      }
      if (_warmGeneration != generation || _warmPlayer != warmPlayer) return;
      openStarted = true;
      await _openAllowedMedia(warmPlayer, warmUrl);
    }

    var setupFailed = false;
    final setup = configureAndOpen().timeout(const Duration(seconds: 5));
    _warmSetupFuture = setup;
    try {
      await setup;
    } catch (error) {
      setupFailed = true;
      debugPrint('[Failover] Warm player setup failed: $error');
    } finally {
      if (_warmSetupFuture == setup) _warmSetupFuture = null;
    }

    if (_warmGeneration != generation || _warmPlayer != warmPlayer) return;
    if (setupFailed) {
      await _disposeWarmPlayer();
      return;
    }

    // Timeout: if warm player doesn't become ready in 10s, dispose it
    _warmTimeoutTimer?.cancel();
    _warmTimeoutTimer = Timer(const Duration(seconds: 10), () async {
      if (!_warmReady) {
        debugPrint('[Failover] Warm pre-buffer timed out');
        await _disposeWarmPlayer();
      }
    });
  }

  /// Dispose the warm pre-buffer player and clean up.
  Future<void> _disposeWarmPlayer() async {
    ++_warmGeneration;
    final playerToDispose = _warmPlayer;
    final setupToFinish = _warmSetupFuture;
    final bufferSubToCancel = _warmBufferSub;

    _warmPlayer = null;
    _warmSetupFuture = null;
    _warmBufferSub = null;
    _warmTimeoutTimer?.cancel();
    _warmTimeoutTimer = null;
    _warmUrl = null;
    _warmReady = false;

    try {
      await bufferSubToCancel?.cancel().timeout(
        const Duration(milliseconds: 750),
      );
    } catch (_) {}
    try {
      await setupToFinish?.timeout(const Duration(seconds: 1));
    } catch (_) {}
    try {
      await playerToDispose?.dispose().timeout(const Duration(seconds: 2));
    } catch (_) {}
  }

  Future<void> _autoFailover() async {
    if (_nativeMediaActive) return;
    if (_preparingChannelSwitch) return;
    if (_autoFailoverInProgress) return;
    if (_currentUrl == null) return;
    if (_alternatives == null &&
        (_failoverGroupUrls == null || _failoverGroupUrls!.isEmpty)) {
      routeSearchProgress.value = const RouteSearchProgress(
        stage: '当前频道没有其他候选线路', index: 0, total: 0);
      if (_currentChannelName != null) {
        onSourcesExhausted?.call(_currentChannelName!);
      }
      return;
    }

    final retryNotBefore = _failoverRetryNotBefore;
    if (retryNotBefore != null && DateTime.now().isBefore(retryNotBefore)) {
      return;
    }

    _autoFailoverInProgress = true;
    try {
      await discardAlternativePreview();
      final playGeneration = _playGeneration;
      final previousUrl = _currentUrl!;
      final availableCandidates = <String>[];
      if (_warmReady && _warmPlayer != null && _warmUrl != null) {
        availableCandidates.add(_warmUrl!);
        debugPrint('[Failover] Warm candidate verified: ${_warmUrl!}');
      }
      for (final url in _getFailoverAlternatives()) {
        if (!availableCandidates.contains(url)) availableCandidates.add(url);
      }
      final candidates = _rankCandidateUrls(availableCandidates,
          preferredUrl: _warmReady ? _warmUrl : null);
      if (candidates.isEmpty) {
        _stallDetector.reset();
        _failoverRetryNotBefore = DateTime.now().add(
          const Duration(seconds: 30),
        );
        routeSearchProgress.value = const RouteSearchProgress(
          stage: '没有剩余候选线路', index: 0, total: 0);
        AppDiagnostics.instance.log('failover_exhausted', {
          'channel': _currentChannelName,
          'candidateCount': 0,
          'retryAfterSeconds': 30,
        });
        if (_currentChannelName != null) {
          onSourcesExhausted?.call(_currentChannelName!);
        }
        return;
      }

      AppDiagnostics.instance.log('failover_started', {
        'channel': _currentChannelName,
        'stream': AppDiagnostics.summarizeStreamUrl(previousUrl),
        'candidateCount': candidates.length,
      });
      _setFailoverSwitching(true);

      _failoverCheckTimer?.cancel();
      await _runPlayStep(
        _disposeWarmPlayer(),
        generation: playGeneration,
        step: 'failover_dispose_warm_player',
        timeout: const Duration(seconds: 3),
        continueOnError: true,
      );
      if (playGeneration != _playGeneration) return;
      _stallDetector.reset();
      String? switchedUrl;
      for (var index = 0; index < candidates.length; index++) {
        await Future<void>.delayed(Duration.zero);
        if (playGeneration != _playGeneration) return;
        final candidateUrl = candidates[index];
        routeSearchProgress.value = RouteSearchProgress(
          stage: '正在自动寻找线路', index: index + 1,
          total: candidates.length, label: routeLabel(candidateUrl),
          active: true,
        );
        final switched = await _switchWithVerification(
          candidateUrl,
          playGeneration,
        );
        if (playGeneration != _playGeneration) return;
        if (switched) {
          switchedUrl = candidateUrl;
          break;
        }
      }
      if (switchedUrl == null && playGeneration == _playGeneration) {
        await _restorePreviousStream(previousUrl, playGeneration);
      }
      _startFailoverMonitor();
      if (switchedUrl != null) {
        _failoverRetryNotBefore = null;
        _currentUrlController.add(switchedUrl);
        lastFailoverChannelId = _alternatives?.channelIdForUrl(switchedUrl);
        onFailover?.call('已自动切换到更稳定线路');
        AppDiagnostics.instance.updatePlaybackContext(
          channelName: _currentChannelName,
          streamUrl: switchedUrl,
        );
        AppDiagnostics.instance.log('failover_succeeded', {
          'channel': _currentChannelName,
          'stream': AppDiagnostics.summarizeStreamUrl(switchedUrl),
        });
        _startStaticFrameMonitor(switchedUrl, playGeneration);
      } else {
        _failoverRetryNotBefore = DateTime.now().add(
          const Duration(seconds: 15),
        );
        routeSearchProgress.value = RouteSearchProgress(
          stage: '候选线路均未播放成功',
          index: candidates.length, total: candidates.length);
        AppDiagnostics.instance.log('failover_exhausted', {
          'channel': _currentChannelName,
          'candidateCount': candidates.length,
          'retryAfterSeconds': 15,
        });
        if (_currentChannelName != null) {
          onSourcesExhausted?.call(_currentChannelName!);
        }
      }
    } finally {
      if (routeSearchProgress.value?.stage == '正在自动寻找线路') {
        routeSearchProgress.value = null;
      }
      _setFailoverSwitching(false);
      _autoFailoverInProgress = false;
    }
  }

  Future<bool> _switchWithVerification(
    String candidateUrl,
    int playGeneration,
  ) async {
    if (playGeneration != _playGeneration || !_routeAllowed(candidateUrl)) return false;
    try {
      _currentUrl = candidateUrl;
      _proxyActive = false;
      await _runPlayStep(
        _streamProxy.stop(),
        generation: playGeneration,
        step: 'failover_stop_stream_proxy',
        timeout: const Duration(seconds: 2),
        continueOnError: true,
      );
      if (playGeneration != _playGeneration) return false;
      await _runPlayStep(
        _enableVideoOutput(),
        generation: playGeneration,
        step: 'failover_enable_video',
        timeout: const Duration(seconds: 1),
        continueOnError: true,
      );
      if (playGeneration != _playGeneration) return false;
      final opened = await _runPlayStep(
        _openAllowedMedia(player, candidateUrl),
        generation: playGeneration,
        step: 'failover_open_media',
        timeout: isActionMoviesUk(candidateUrl)
            ? const Duration(seconds: 35)
            : const Duration(seconds: 5),
      );
      if (!opened) return false;
      await _runPlayStep(
        _bufferManager.applyForStream(candidateUrl, this),
        generation: playGeneration,
        step: 'failover_apply_buffer',
        timeout: const Duration(seconds: 2),
        continueOnError: true,
      );
      if (playGeneration != _playGeneration) return false;
      await _runPlayStep(
        player.setVolume(100.0),
        generation: playGeneration,
        step: 'failover_set_volume',
        timeout: const Duration(seconds: 2),
        continueOnError: true,
      );
      if (playGeneration != _playGeneration) return false;
      final ready = await _waitForPlayable(
          candidateUrl, timeout: const Duration(seconds: 10));
      if (playGeneration != _playGeneration) return false;
      if (ready && _routeAllowed(candidateUrl)) {
        _recordPlaybackReadyOnce(candidateUrl, playGeneration);
        _scheduleAudioCheck(candidateUrl);
        _scheduleVideoCheck(candidateUrl, playGeneration);
        _scheduleQualityCheck(candidateUrl, playGeneration);
        return true;
      }
    } catch (error) {
      debugPrint('[Failover] Candidate failed: $error');
      AppDiagnostics.instance.log('failover_candidate_error', {
        'channel': _currentChannelName,
        'stream': AppDiagnostics.summarizeStreamUrl(candidateUrl),
        'error': error.toString(),
      });
    }

    if (playGeneration != _playGeneration) return false;
    _failedFailoverUrls.add(candidateUrl);
    _healthTracker?.recordStall(candidateUrl);
    return false;
  }

  Future<void> _restorePreviousStream(
    String previousUrl,
    int playGeneration,
  ) async {
    if (playGeneration != _playGeneration) return;
    await _retirementGuard?.refresh();
    if (playGeneration != _playGeneration) return;
    if (!_routeAllowed(previousUrl)) {
      await stop();
      routeSearchProgress.value = const RouteSearchProgress(
          stage: '原线路已永久淘汰，禁止恢复', index: 0, total: 0);
      return;
    }
    debugPrint('[Failover] Restoring previous stream: $previousUrl');
    _currentUrl = previousUrl;
    await _runPlayStep(
      _enableVideoOutput(),
      generation: playGeneration,
      step: 'failover_restore_video',
      timeout: const Duration(seconds: 1),
      continueOnError: true,
    );
    if (playGeneration != _playGeneration) return;
    final restored = await _runPlayStep(
      _openAllowedMedia(player, previousUrl),
      generation: playGeneration,
      step: 'failover_restore_media',
      timeout: isActionMoviesUk(previousUrl)
            ? const Duration(seconds: 35)
            : const Duration(seconds: 5),
    );
    if (restored) {
      await _runPlayStep(
        _bufferManager.applyForStream(previousUrl, this),
        generation: playGeneration,
        step: 'failover_restore_buffer',
        timeout: const Duration(seconds: 2),
        continueOnError: true,
      );
      if (playGeneration != _playGeneration) return;
      _scheduleAudioCheck(previousUrl);
      _scheduleVideoCheck(previousUrl, playGeneration);
    }
  }

  Future<void>? _disposeFuture;

  Future<void> dispose() => _disposeFuture ??= _dispose();

  Future<void> _dispose() async {
    _disposed = true;
    await _closeIosMediaForSwitch();
    await _subtitleWarmPlayer?.dispose();
    _subtitleWarmPlayer = null;
    ++_playGeneration;
    ++_channelSwitchGeneration;
    _bufferManager.stop();
    _qualityCheckTimer?.cancel();
    _videoCheckTimer?.cancel();
    _bufferTrackTimer?.cancel();
    _failoverCheckTimer?.cancel();
    _resetStaticFrameMonitor();
    await _retirementSubscription?.cancel();
    await _retirementCleanup;
    await discardPreparedChannel();
    await discardAlternativePreview();
    alternativePreviewState.dispose();
    channelSwitching.dispose();
    activeVideoController.dispose();
    previewVideoController.dispose();
    channelPreviewProgress.dispose();
    routeSearchProgress.dispose();
    _localCastMute?.dispose();
    AppDiagnostics.instance.log('player_disposing', {
      'channel': _currentChannelName,
    });
    _bufferManager.stop();
    _qualityCheckTimer?.cancel();
    _videoCheckTimer?.cancel();
    _resetStaticFrameMonitor();
    await _tracksSub?.cancel();
    await _playbackErrorLogSub?.cancel();
    await _playingLogSub?.cancel();
    await _macAudioLogSub?.cancel();
    await _bufferTrackSub?.cancel();
    _bufferTrackTimer?.cancel();
    _failoverCheckTimer?.cancel();
    await _disposeWarmPlayer();
    await _healthTracker?.save();
    await _streamProxy.stop();
    await _player?.dispose();
    await _currentUrlController.close();
    await _failoverSwitchingController.close();
    await _activePlayerController.close();
  }
}

class _PreparedChannel {
  final Player player;
  final VideoController controller;
  final String url;
  final String? channelId;
  final String? epgChannelId;
  final String? tvgId;
  final String? channelName;
  final String? vanityName;
  final String? originalName;
  final List<String>? failoverGroupUrls;
  final bool allowAudioOnly;

  const _PreparedChannel({
    required this.player,
    required this.controller,
    required this.url,
    required this.channelId,
    required this.epgChannelId,
    required this.tvgId,
    required this.channelName,
    required this.vanityName,
    required this.originalName,
    required this.failoverGroupUrls,
    required this.allowAudioOnly,
  });
}

/// Riverpod provider for the player service (singleton).
final playerServiceProvider = Provider<PlayerService>((ref) {
  final database = ref.read(databaseProvider);
  final retirementGuard = RetiredRouteGuard(
    read: database.getBlockedStreamUrls,
    beforeOpen: (url) => ref.read(sourceMaintenanceCoordinatorProvider).routeStates.beforeOpen(url),
    updates: database.select(database.blockedStreamRoutes).watch().map(
      (rows) => rows.map((row) => row.streamUrl).toSet(),
    ),
  );
  final service = PlayerService(retirementGuard: retirementGuard);
  ref.onDispose(() => unawaited(retirementGuard.dispose()));
  final casting = ref.read(castServiceProvider);
  service.castService = casting;
  final muteSubscription = casting.statusStream.listen((_) {
    unawaited(service.syncLocalCastMute(casting.isCasting));
  });
  ref.onDispose(() => muteSubscription.cancel());
  final castSubscription = service.currentUrlStream.listen((url) {
    if (url != null && casting.isCasting) {
      unawaited(
        casting.switchChannel(
          casting.relayAirPlay ? (service.castUrl ?? url) : url,
          title: service._currentChannelName ?? 'BobTV',
        ),
      );
    }
  });
  ref.onDispose(() => castSubscription.cancel());
  // Inject failover services
  try {
    final alternatives = ref.read(streamAlternativesProvider);
    final health = ref.read(streamHealthTrackerProvider);
    service.configureFailover(alternatives, health);
    final community = ref.read(bobTvCommunityProvider);
    service.onReviewedPlaybackVerdict = (channelId, url, playable) {
      unawaited(community.reportPlayback(
        channelId: channelId, url: url, playable: playable,
      ));
    };
  } catch (_) {
    // Services may not be available yet — failover will be disabled
  }
  ref.onDispose(() => unawaited(service.dispose()));
  return service;
});
