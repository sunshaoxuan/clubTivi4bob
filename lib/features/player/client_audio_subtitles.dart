import 'ios_native_media.dart';
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:media_kit/media_kit.dart';
import '../../core/app_diagnostics.dart';
import '../../core/server_egress.dart';
import 'hls_buffer_proxy.dart';
import 'source_clock.dart';
import 'client_subtitle_runtime.dart';
import 'client_audio_window.dart';
import 'client_audio_language_hint.dart';
import 'live_subtitle_timeline.dart';
import 'local_subtitle_resources.dart';
import 'local_subtitle_alignment.dart';
import 'subtitle_policy.dart';
import 'subtitle_preferences.dart';
import 'subtitle_programme_context.dart';
import 'subtitle_status.dart';
import 'subtitle_variants.dart';
import 'offline_asr_policy.dart';

class _ObservationRejected implements Exception {}

class _SubtitleAccessRefused implements Exception {}

class _ProgrammeRejected implements Exception {
  const _ProgrammeRejected();
}

class _ResourceAdmissionDeferred implements Exception {
  const _ResourceAdmissionDeferred(this.seconds);
  final int seconds;
}

/// One local decoder tap and offline ASR worker per viewing session. Resource-first sessions keep alignment on the device; legacy sessions
/// send text observations. Video and PCM always stay on the device.
class ClientAudioSubtitles {
  ClientAudioSubtitles(
    this.player,
    this.endpoint,
    this.segmentAt, {
    required this.onChanged,
    this.programmeLookup,
    http.Client? client,
    LocalSubtitleResourceCache? resourceCache,
    required ValueNotifier<SubtitleVariantOptions> variantOptions,
  }) : _client = client ?? http.Client(),
       _resourceCache = resourceCache ?? LocalSubtitleResourceCache.shared,
       _variants = SubtitleVariantSelection(
         variantOptions,
         SubtitlePreferences.instance.language.tag,
       );
  final Player player;
  final Uri endpoint;
  final HlsPlaybackSegment? Function(double) segmentAt;
  final VoidCallback onChanged;
  final SubtitleProgrammeLookup? programmeLookup;
  final SubtitleVariantSelection _variants;
  bool get hasPinnedVariant => _variants.hasPin;
  bool get usesLocalResourceTimeline => _resourceProtocol;
  bool get hasDownloadedSubtitleResources => _resourceAlignment.hasResources;
  bool get recognitionStarted => _recognitionStarted;
  LocalAlignmentProof? get localResourceAlignmentProof =>
      _resourceAlignment.proof;
  static int _nextLabel = 0;
  final label = 'bobtv_pcm_${_nextLabel++}';
  static bool get supported => ClientSubtitleRuntime.available;
  String? _workerModel;
  String? _iosRecognitionId;
  String? get _modelPath =>
      ClientSubtitleRuntime.cjkQaModel ?? ClientSubtitleRuntime.model;
  String text = '';
  SubtitlePhase phase = SubtitlePhase.searching;
  String? _source, _session;
  Map<String, dynamic>? _programme;
  bool _usesPlayerGuide = false;
  bool _playerProgrammeStale = false;
  LiveSubtitleTimeline? _timeline;
  Process? _worker;
  Directory? _directory;
  StreamSubscription<String>? _lines;
  Timer? _timer, _poll, _startupRetry, _workerRetry;
  int _workerFailures = 0;
  int _startupFailures = 0;
  final http.Client _client;
  bool _polling = false, _queuedRefresh = false;
  Completer<Map<String, dynamic>>? _recognition;
  bool _disposed = false,
      _sampling = false,
      _recognizing = false,
      _active = false;
  bool _recognitionStarted = false;
  int _workerGeneration = 0;
  bool _attached = false, _workerFailed = false, _clockAvailable = true;
  bool _transportLocked = false;
  double _localSubtitleOffset = 0;
  bool _localAlignmentActive = false;
  bool _resourceProtocol = false, _resourceNegotiated = false;
  bool _resourceLoading = false, _resourceRenewing = false;
  bool _resourceSessionRejected = false;
  int _resourceGeneration = 0;
  String? _resourceSignature, _resourceProofSignature, _resourceAudioLanguage;
  Timer? _resourceAdmissionRetry;
  String? _resourceAdmissionSignature;
  int _resourceAdmissionRetries = 0;
  final _terminalResourceVersions = <String>{};
  String _resourceState = 'pending';
  final _resourceAlignment = LocalSubtitleAlignment();
  final LocalSubtitleResourceCache _resourceCache;
  List<DownloadedSubtitleResource> _downloadedResources = [];

  void _clearLocalAlignment() {
    _localAlignmentActive = false;
    _localSubtitleOffset = 0;
    _resourceAlignment.clearClock();
    _resourceProofSignature = null;
  }

  bool _audioLanguageSupported = false;
  final _systemAsrRetry = <String, DateTime>{};
  bool _recoveryTimedOut = false;
  bool _verifiedProgrammeClock = false;
  bool _coldRecognition = true, _waitingForPlaybackBuffer = false;
  double _lastClockObservation = -1;
  String? _clockSignature, _audioTrackId;
  int _epoch = 0, _nativeEpoch = -1, _sequence = -1, _serial = 0;
  String? _asset;
  bool? _ad;
  double _lastEnd = -1, _lastAnalysisEnd = -1;
  final _speechWindows = ContinuousPcmWindows();
  ({
    double start,
    double end,
    List<dynamic> words,
    int epoch,
    String asset,
    String? audioLanguage,
    Object? programmeKey,
  })?
  _lastSpeech;
  final _chunks = <PcmChunk>[];
  final _playbackBudget = SpeechPlaybackBudget();
  final _englishAudioEvidence = EnglishAudioEvidence();
  Object? _requestedProgrammeKey;
  DateTime _lastResponse = DateTime(1970);
  DateTime? _lastProgrammeSuccess;
  static const _programmeReadGrace = Duration(seconds: 15);
  int uploadedBytes = 0, downloadedBytes = 0;
  NativePlayer? get _native =>
      player.platform is NativePlayer ? player.platform as NativePlayer : null;
  Future<void> start(String source, Map<String, Object?>? programme) async {
    if (_disposed) return;
    _cancelResourceAdmissionRetry();
    _startupRetry?.cancel();
    _usesPlayerGuide =
        _usesPlayerGuide || programme?['contextKind'] == 'player-epg-v1';
    try {
      await _start(source, programme);
      _startupFailures = 0;
    } catch (error) {
      _cancelResourceAdmissionRetry();
      _timer?.cancel();
      _poll?.cancel();
      final worker = _worker;
      _worker = null;
      worker?.kill();
      await _lines?.cancel();
      _lines = null;
      try {
        await worker?.exitCode.timeout(const Duration(seconds: 2));
      } catch (_) {}
      try {
        await _directory?.delete(recursive: true);
      } catch (_) {}
      _directory = null;
      _session = null;
      if (_disposed) return;
      if (error is _SubtitleAccessRefused) {
        _resourceSessionRejected = true;
        _rejectResources();
        rethrow;
      }
      if (error is _ProgrammeRejected) {
        phase = SubtitlePhase.programmeUnavailable;
        onChanged();
      } else {
        failed();
      }
      final seconds = math.min(60, 5 * (1 << math.min(_startupFailures++, 4)));
      AppDiagnostics.instance.log('client_subtitle_start_retry', {
        'delaySeconds': seconds,
      });
      _startupRetry = Timer(Duration(seconds: seconds), () {
        unawaited(_retryStart(source));
      });
      rethrow;
    }
  }

  Future<Map<String, Object?>?> _currentPlayerProgramme(String source) async {
    try {
      return await programmeLookup
          ?.call(source)
          .timeout(const Duration(milliseconds: 500));
    } catch (_) {
      return null;
    }
  }

  Future<void> _retryStart(String source) async {
    final programme = _usesPlayerGuide
        ? await _currentPlayerProgramme(source)
        : null;
    if (_disposed) return;
    try {
      await start(source, programme);
    } catch (_) {
      // The next retry retains the same playback and obtains a fresh mapping.
    }
  }

  Future<void> _start(String source, Map<String, Object?>? programme) async {
    _source = source;
    final request = _variants.request;
    if (_usesPlayerGuide && programme == null) {
      throw const _ProgrammeRejected();
    }
    final body = await _openSession(programme, request);
    if (_disposed) return;
    _requestedProgrammeKey = programme?['key'];
    _session = body['session'] as String;
    _accept(body, request, acknowledgesRequest: !_variants.hasPin);
    if (_variants.pending) unawaited(_refresh());
    _poll = Timer.periodic(
      const Duration(seconds: 5),
      (_) => unawaited(_refresh()),
    );
    if (!_resourceProtocol) await _startRecognitionIfReady();
  }

  Future<void> _startRecognitionIfReady() async {
    if (_disposed ||
        _recognitionStarted ||
        (_resourceProtocol
            ? !_resourceAlignment.hasResources
            : !_variants.hasResources)) {
      return;
    }
    _recognitionStarted = true;
    final generation = _workerGeneration;
    try {
      if (_clockAvailable) await _launchWorker(generation);
      if (_disposed || generation != _workerGeneration) return;
      _workerFailed = false;
      _recoveryTimedOut = false;
      _timer = Timer.periodic(
        const Duration(milliseconds: 100),
        (_) => unawaited(_tick()),
      );
      AppDiagnostics.instance.log('client_asr_ready', {
        'engine': Platform.isIOS ? 'apple-on-device' : 'whisper.cpp-v1.8.2',
        'model': _workerModel,
        'cpuVariant': (ClientSubtitleRuntime.asr?.contains('avx2') ?? false)
            ? 'avx2'
            : 'baseline',
        'audioUploaded': false,
      });
    } catch (_) {
      if (generation == _workerGeneration) await _abortRecognitionStartup();
      rethrow;
    }
  }

  Future<void> _abortRecognitionStartup() async {
    _workerGeneration++;
    _workerRetry?.cancel();
    _workerRetry = null;
    _recognitionStarted = false;
    _timer?.cancel();
    _timer = null;
    final worker = _worker, lines = _lines, directory = _directory;
    _worker = null;
    _lines = null;
    _directory = null;
    worker?.kill();
    await lines?.cancel();
    try {
      await worker?.exitCode.timeout(const Duration(seconds: 2));
    } catch (_) {}
    try {
      await directory?.delete(recursive: true);
    } catch (_) {}
  }

  Future<Map<String, dynamic>> _openSession(
    Map<String, Object?>? programme,
    SubtitleVariantRequest request,
  ) async {
    Future<Map<String, dynamic>> open(Map<String, Object?>? context) =>
        _post('sessions', {
          'source': _source,
          'programme': context,
          'language': request.query['language'],
          'features': ['clientClockV1', 'resourceTimelineV1'],
        });
    try {
      return await open(programme);
    } on _ProgrammeRejected {
      // A stale server EPG key can be resolved by the service using the
      // same public route. Never discard a player-selected guide binding.
      if (_disposed ||
          programme == null ||
          _usesPlayerGuide ||
          programme['programmeSourceId'] == null) {
        rethrow;
      }
      return open(null);
    }
  }

  Future<void> _launchWorker([int? expectedGeneration]) async {
    final generation = expectedGeneration ?? _workerGeneration;
    _coldRecognition = true;
    final directory = await Directory.systemTemp.createTemp(
      'bobtv-client-asr-',
    );
    if (_disposed || generation != _workerGeneration) {
      await directory.delete(recursive: true);
      return;
    }
    _directory = directory;
    if (Platform.isIOS) {
      _workerModel = 'AppleOnDeviceSpeech';
      return;
    }
    final ready = Completer<void>();
    final worker = await Process.start(ClientSubtitleRuntime.asr!, [
      _modelPath!,
    ]);
    if (_disposed || generation != _workerGeneration) {
      worker.kill();
      try {
        await worker.exitCode.timeout(const Duration(seconds: 2));
      } catch (_) {}
      try {
        await directory.delete(recursive: true);
      } catch (_) {}
      return;
    }
    _worker = worker;
    _lines = worker.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen((line) {
          if (!identical(_worker, worker)) return;
          try {
            final message = jsonDecode(line) as Map<String, dynamic>;
            if (message['ready'] == true && !ready.isCompleted) {
              _workerModel = message['model'] as String?;
              ready.complete();
            } else if (_recognition != null && !_recognition!.isCompleted) {
              _recognition!.complete(message);
            }
          } catch (_) {
            /* A malformed worker response cannot affect playback. */
          }
        });
    unawaited(worker.stderr.drain<void>());
    unawaited(
      worker.exitCode.then((code) {
        AppDiagnostics.instance.log('client_asr_exit', {
          'code': code,
          'current': identical(_worker, worker),
        });
        if (!ready.isCompleted) {
          ready.completeError(StateError('Offline ASR worker exited'));
        }
        if (identical(_worker, worker)) {
          if (_recognition != null && !_recognition!.isCompleted) {
            _recognition!.completeError(
              StateError('Offline ASR worker exited'),
            );
          }
          if (_timer?.isActive == true && !_disposed) {
            _workerFailed = true;
            if (!_transportLocked) {
              _timeline = null;
              _clearLocalAlignment();
            }
            failed();
            _scheduleWorkerRetry();
          }
        }
      }),
    );
    await ready.future.timeout(const Duration(seconds: 30));
    if (_disposed) return;
  }

  void _scheduleWorkerRetry() {
    if (_disposed ||
        !_clockAvailable ||
        _session == null ||
        (_resourceProtocol &&
            (!_resourceAlignment.hasResources || _resourceSessionRejected)) ||
        _workerRetry?.isActive == true) {
      return;
    }
    final delay = math.min(60, 5 * (1 << math.min(_workerFailures++, 4)));
    AppDiagnostics.instance.log('client_asr_restart_scheduled', {
      'delaySeconds': delay,
    });
    final generation = _workerGeneration;
    _workerRetry = Timer(Duration(seconds: delay), () async {
      _workerRetry = null;
      if (_disposed || !_clockAvailable || generation != _workerGeneration) {
        return;
      }
      final previous = _worker, lines = _lines, directory = _directory;
      _worker = null;
      _lines = null;
      _directory = null;
      previous?.kill();
      await lines?.cancel();
      try {
        await previous?.exitCode.timeout(const Duration(seconds: 2));
      } catch (_) {}
      try {
        await directory?.delete(recursive: true);
      } catch (_) {}
      if (_disposed || generation != _workerGeneration) return;
      // Decoder capture has its own lifetime. A recognition timeout must not
      // discard dialogue captured while the ASR worker was restarting.
      try {
        await _launchWorker(generation);
        if (_disposed || !_clockAvailable || generation != _workerGeneration) {
          return;
        }
        _recognitionStarted = true;
        _timer ??= Timer.periodic(
          const Duration(milliseconds: 100),
          (_) => unawaited(_tick()),
        );
        _workerFailed = false;
        _recoveryTimedOut = false;
        AppDiagnostics.instance.log('client_asr_restarted', {
          'epoch': _epoch,
          'playbackRestarted': false,
        });
      } catch (_) {
        _scheduleWorkerRetry();
      }
    });
  }

  Future<Map<String, dynamic>> _post(
    String path,
    Map<String, Object?> body,
  ) async {
    final uri = endpoint.resolve(path);
    if (!ServerEgress.canConnect(uri)) {
      throw const FormatException('Unreviewed subtitle endpoint');
    }
    final encoded = jsonEncode(body);
    uploadedBytes += utf8.encode(encoded).length;
    final response = await _client
        .post(uri, headers: {'Content-Type': 'application/json'}, body: encoded)
        .timeout(const Duration(seconds: 8));
    downloadedBytes += response.bodyBytes.length;
    if (response.statusCode != 200) {
      AppDiagnostics.instance.log('client_subtitle_http_error', {
        'status': response.statusCode,
        'operation': path.contains('observations') ? 'observations' : 'session',
      });
      if (response.statusCode == 401 || response.statusCode == 403) {
        throw _SubtitleAccessRefused();
      }
      if (path == 'sessions' && response.statusCode == 404) {
        final error = jsonDecode(response.body);
        if (error is Map &&
            error['error'] == 'unsupported_or_stale_programme') {
          throw const _ProgrammeRejected();
        }
      }
      if (path.endsWith('/observations') && response.statusCode == 404) {
        throw _ObservationRejected();
      }
      throw HttpException('Subtitle response ${response.statusCode}');
    }
    return jsonDecode(response.body) as Map<String, dynamic>;
  }

  void preferencesChanged() {
    if (_variants.setLanguage(SubtitlePreferences.instance.language.tag)) {
      _selectionChanged();
    } else {
      render();
    }
  }

  void selectVariant(String? id, int scope) {
    if (!_disposed && _variants.select(id, scope)) _selectionChanged();
  }

  Future<bool> retrySearch(String language) async {
    final session = _session;
    final programme = _programme;
    if (_disposed || session == null || programme == null) return false;
    try {
      await _post('sessions/$session/search', {
        'source': _source,
        'programme': programme,
        'programmeKey': programme['key'],
        'language': language,
      });
      if (_disposed || session != _session) return false;
      unawaited(_refresh());
      return true;
    } catch (_) {
      return false;
    }
  }

  void _selectionChanged() {
    _cancelResourceAdmissionRetry();
    _resourceGeneration++;
    _resourceSignature = null;
    _downloadedResources = [];
    _resourceAlignment.reject();
    _timeline = null;
    _clearLocalAlignment();
    _transportLocked = false;
    _lastAnalysisEnd = double.negativeInfinity;
    _speechWindows.reset();
    phase = SubtitlePhase.synchronizing;
    render();
    unawaited(_refresh());
  }

  Future<void> _refresh() async {
    final session = _session;
    if (_disposed || session == null || _resourceSessionRejected) return;
    if (_polling) {
      _queuedRefresh = true;
      return;
    }
    _polling = true;
    final request = _variants.request;
    try {
      if (_usesPlayerGuide && _source != null) {
        final next = await _currentPlayerProgramme(_source!);
        if (_disposed || session != _session) return;
        if (next == null &&
            _programme != null &&
            _lastProgrammeSuccess != null &&
            DateTime.now().difference(_lastProgrammeSuccess!) <
                _programmeReadGrace) {
          // A short guide read failure must not erase a usable caption clock.
          // After the grace expires, null is treated as a real unmapped guide.
          _playerProgrammeStale = false;
        } else if (next == null || next['key'] != _programme?['key']) {
          _playerProgrammeStale = true;
          _timeline = null;
          _clearLocalAlignment();
          _transportLocked = false;
          phase = SubtitlePhase.programmeUnavailable;
          render();
          await _renewProgramme(session, next);
          return;
        } else {
          _playerProgrammeStale = false;
        }
      }
      final response = await _client
          .get(
            endpoint
                .resolve('sessions/$session')
                .replace(
                  queryParameters: {
                    ...request.query,
                    if (_resourceProtocol && _resourceAudioLanguage != null)
                      'audioLanguage': _resourceAudioLanguage!,
                  },
                ),
          )
          .timeout(const Duration(seconds: 5));
      downloadedBytes += response.bodyBytes.length;
      if (_disposed || session != _session || !_variants.isCurrent(request)) {
        return;
      }
      if (response.statusCode == 200) {
        _playerProgrammeStale = false;
        _accept(
          jsonDecode(response.body) as Map<String, dynamic>,
          request,
          acknowledgesRequest: true,
        );
      } else if (_resourceProtocol &&
          (response.statusCode == 401 || response.statusCode == 403)) {
        _resourceSessionRejected = true;
        _poll?.cancel();
        _rejectResources();
      } else if (response.statusCode == 404) {
        final next = _usesPlayerGuide && _source != null
            ? await _currentPlayerProgramme(_source!)
            : null;
        if (!_usesPlayerGuide || next != null) {
          await _renewProgramme(session, next);
        }
      }
    } on _ProgrammeRejected {
      if (!_disposed && session == _session) {
        _playerProgrammeStale = true;
        _timeline = null;
        _clearLocalAlignment();
        _transportLocked = false;
        render();
      }
    } catch (_) {
    } finally {
      _polling = false;
      if (_queuedRefresh && !_disposed) {
        _queuedRefresh = false;
        unawaited(_refresh());
      }
    }
  }

  Future<void> _renewProgramme(
    String session,
    Map<String, Object?>? next,
  ) async {
    if (_disposed || session != _session) return;
    _cancelResourceAdmissionRetry();
    _variants.renewSession();
    final replacement = _variants.request;
    final body = await _openSession(next, replacement);
    if (_disposed || session != _session) return;
    _requestedProgrammeKey = next?['key'];
    _session = body['session'] as String;
    _cancelResourceAdmissionRetry();
    _resourceGeneration++;
    _resourceNegotiated = false;
    _resourceAudioLanguage = null;
    _resourceSignature = null;
    _resourceAlignment.reject();
    _downloadedResources = [];
    _playerProgrammeStale = false;
    _epoch++;
    _chunks.clear();
    _speechWindows.reset();
    _timeline = null;
    _asset = null;
    _lastEnd = -1;
    _lastAnalysisEnd = -1;
    _accept(body, replacement, acknowledgesRequest: !_variants.hasPin);
    _queuedRefresh = _queuedRefresh || _variants.pending;
  }

  void _accept(
    Map<String, dynamic> body,
    SubtitleVariantRequest request, {
    required bool acknowledgesRequest,
  }) {
    if (_disposed ||
        _playerProgrammeStale ||
        (body['session'] != _session && _session != null) ||
        !_variants.isCurrent(request)) {
      return;
    }
    if (body['resourceTimelineV1'] == true &&
        (body['source'] != _source ||
            body['programme'] is! Map ||
            body['programmeKey'] != (body['programme'] as Map)['key'])) {
      _rejectResources();
      return;
    }
    if (_resourceProtocol &&
        _resourceNegotiated &&
        _programme != null &&
        body['programme'] is Map &&
        (body['programme'] as Map)['key'] != _programme!['key']) {
      _rejectResources();
      if (!_resourceRenewing && _session != null) {
        _resourceRenewing = true;
        final previousSession = _session!;
        unawaited(() async {
          try {
            final next = _usesPlayerGuide && _source != null
                ? await _currentPlayerProgramme(_source!)
                : null;
            if (!_usesPlayerGuide || next != null) {
              await _renewProgramme(previousSession, next);
            }
          } catch (_) {
          } finally {
            _resourceRenewing = false;
          }
        }());
      }
      phase = SubtitlePhase.programmeUnavailable;
      onChanged();
      return;
    }
    if (!_resourceNegotiated) {
      _resourceProtocol = body['resourceTimelineV1'] == true;
      _resourceNegotiated = true;
      if (!_resourceProtocol) {
        AppDiagnostics.instance.log('client_subtitle_legacy_fallback', {
          'resourceProtocolAvailable': false,
        });
      }
    } else if (_resourceProtocol && body['resourceTimelineV1'] != true) {
      _rejectResources();
      return;
    }
    _audioLanguageSupported = body['audioLanguageV1'] == true;
    final programme = body['programme'];
    if (programme is Map &&
        _programme != null &&
        programme['key'] != _programme!['key']) {
      _verifiedProgrammeClock = false;
    }
    if (programme is Map) {
      _programme = Map<String, dynamic>.from(programme);
      _lastProgrammeSuccess = DateTime.now();
    }
    final status = body['subtitleStatus'] as Map?;
    final awaitingSelection = _variants.awaitingRefresh;
    final variants = _variants.accept(
      body['programmeKey'] ?? _programme?['key'],
      status,
      acknowledgesRequest: acknowledgesRequest,
    );
    if (awaitingSelection && !_variants.awaitingRefresh) {
      _lastAnalysisEnd = double.negativeInfinity;
      _speechWindows.reset();
      final sample = _lastSpeech;
      if (_variants.pending &&
          sample != null &&
          !_disposed &&
          _ad == false &&
          sample.epoch == _epoch &&
          sample.asset == _asset &&
          sample.programmeKey == _programme?['key'] &&
          (_lastEnd - sample.end).abs() < 16) {
        unawaited(
          _observe(
            sample.start,
            sample.end,
            sample.words,
            sample.epoch,
            sample.asset,
            false,
            audioLanguage: sample.audioLanguage,
          ),
        );
      }
    }
    _transportLocked =
        variants.render && body['transportClockVerified'] == true;
    if (_transportLocked) _verifiedProgrammeClock = true;
    if (!_resourceProtocol && !_recognitionStarted && _variants.hasResources) {
      unawaited(
        _startRecognitionIfReady().catchError((Object error, StackTrace stack) {
          if (!_disposed) {
            AppDiagnostics.instance.log('client_asr_start_error', {
              'errorType': error.runtimeType.toString(),
            });
            failed();
          }
        }),
      );
    }
    phase = switch (status?['phase']) {
      'searching' => SubtitlePhase.searching,
      'unavailable' => SubtitlePhase.unavailable,
      'programme_unavailable' => SubtitlePhase.programmeUnavailable,
      'service_unavailable' => SubtitlePhase.serviceUnavailable,
      _ => SubtitlePhase.synchronizing,
    };
    final nextTimeline = variants.render
        ? LiveSubtitleTimeline.decode(
            body,
            session: _session!,
            source: _source!,
          )
        : null;
    // Older services emit null program for generic EPG even after a
    // verified acoustic match. Require the exact programme requested by
    // this session, with a current time interval and the actual media asset.
    final key = _requestedProgrammeKey;
    final now = DateTime.now().millisecondsSinceEpoch ~/ 1000;
    if (!_resourceProtocol &&
        nextTimeline != null &&
        programme is Map &&
        key is String &&
        key.isNotEmpty &&
        key == body['programmeKey'] &&
        programme['key'] == key &&
        programme['movieId'] == null &&
        programme['startUtc'] is int &&
        programme['startUtc'] <= now &&
        programme['stopUtc'] is int &&
        programme['stopUtc'] > now) {
      for (final window in nextTimeline.windows) {
        if (window['state'] == 'LOCKED' &&
            window['program'] == null &&
            window['asset'] != null &&
            window['asset'] ==
                segmentAt(player.state.position.inMicroseconds / 1e6)?.asset) {
          window['program'] = key;
        }
      }
    }
    // Keep a valid local offset across identical refreshes, but reacquire it
    // whenever the downloaded timeline actually changes.
    final timelineChanged =
        (_timeline == null) != (nextTimeline == null) ||
        (_timeline != null &&
            nextTimeline != null &&
            jsonEncode(_timeline!.windows) != jsonEncode(nextTimeline.windows));
    if (timelineChanged && !_resourceProtocol) _clearLocalAlignment();
    _timeline = nextTimeline;
    _lastResponse = DateTime.now();
    if (_resourceProtocol) {
      _syncResourceManifest(body, _variants.request);
    }
    render();
    if (variants.refresh) unawaited(_refresh());
  }

  void failed() {
    phase = SubtitlePhase.serviceUnavailable;
    onChanged();
  }

  void _rejectResources() {
    _cancelResourceAdmissionRetry();
    _resourceGeneration++;
    _resourceAlignment.reject();
    _downloadedResources = [];
    _resourceState = 'unavailable';
    _resourceLoading = false;
    _resourceSignature = null;
    _clearLocalAlignment();
    if (_resourceProtocol) {
      unawaited(_abortRecognitionStartup());
      _recognitionStarted = false;
    }
    text = '';
    phase = SubtitlePhase.unavailable;
    onChanged();
  }

  void _syncResourceManifest(
    Map<String, dynamic> body,
    SubtitleVariantRequest request,
  ) {
    final manifest = body['resourceManifest'];
    final key = _programme?['key'];
    if (manifest is! Map ||
        key is! String ||
        manifest['programmeKey'] != key ||
        manifest['resources'] is! List ||
        (manifest['resources'] as List).length > 3 ||
        !const {
          'available',
          'pending',
          'unavailable',
        }.contains(manifest['state'])) {
      _rejectResources();
      return;
    }
    final session = _session;
    if (session == null) return;
    _resourceAlignment.configure(
      '$session:$_source',
      key,
      SubtitlePreferences.instance.language.tag,
      _variants.pinnedId,
    );
    final signature = jsonEncode([session, key, request.query, manifest]);
    if (signature == _resourceSignature) return;
    _resourceAdmissionRetry?.cancel();
    _resourceAdmissionRetry = null;
    if (signature != _resourceAdmissionSignature) {
      _resourceAdmissionSignature = signature;
      _resourceAdmissionRetries = 0;
      _terminalResourceVersions.clear();
    }
    final descriptors = <SubtitleResourceDescriptor>[];
    try {
      for (final row in manifest['resources'] as List) {
        if (row is! Map) {
          throw const FormatException('Invalid resource manifest');
        }
        descriptors.add(SubtitleResourceDescriptor.parse(row));
      }
      if (descriptors.map((d) => d.id).toSet().length != descriptors.length ||
          (manifest['state'] == 'available') != descriptors.isNotEmpty) {
        throw const FormatException('Invalid resource availability');
      }
    } catch (_) {
      _rejectResources();
      return;
    }
    _resourceSignature = signature;
    _resourceState = manifest['state'] as String;
    final generation = ++_resourceGeneration;
    final versions = descriptors.map((d) => d.version).toSet();
    _downloadedResources = _downloadedResources
        .where((r) => versions.contains(r.descriptor.version))
        .toList();
    _resourceAlignment.install(_downloadedResources);
    if (descriptors.isEmpty) {
      if (_recognitionStarted) {
        unawaited(_abortRecognitionStartup());
        _recognitionStarted = false;
      }
      return;
    }
    _resourceLoading = true;
    unawaited(() async {
      try {
        final downloaded = <DownloadedSubtitleResource>[];
        int? deferredSeconds;
        for (final descriptor in descriptors) {
          if (_disposed || generation != _resourceGeneration) return;
          final resourceVersion = '${descriptor.id}:${descriptor.version}';
          if (_terminalResourceVersions.contains(resourceVersion)) continue;
          DownloadedSubtitleResource resource;
          try {
            resource = await _resourceCache.load(descriptor, key, () async {
              if (_disposed ||
                  generation != _resourceGeneration ||
                  session != _session) {
                throw const SubtitleResourceFetchCancelled();
              }
              final uri = endpoint.resolve(
                'sessions/$session/resources/${descriptor.id}/${descriptor.version}',
              );
              if (!ServerEgress.canConnect(uri)) {
                throw const FormatException('Unreviewed resource endpoint');
              }
              final response = await _client
                  .send(http.Request('GET', uri))
                  .timeout(const Duration(seconds: 8));
              if (response.statusCode == 429) {
                // Only the fixed, bounded admission response is retryable.
                // Unknown 429s, authorization refusals and invalid files keep
                // their existing terminal behavior.
                final denial = BytesBuilder(copy: false);
                await for (final chunk in response.stream.timeout(
                  const Duration(seconds: 2),
                )) {
                  if (denial.length + chunk.length > 256) {
                    throw const FormatException('Invalid resource admission');
                  }
                  denial.add(chunk);
                }
                final detail = jsonDecode(utf8.decode(denial.takeBytes()));
                if (detail is Map &&
                    detail.length == 1 &&
                    detail['error'] == 'subtitle_download_limit') {
                  final hint = int.tryParse(
                    response.headers['retry-after'] ?? '',
                  );
                  throw _ResourceAdmissionDeferred(
                    hint != null && hint >= 1 && hint <= 30 ? hint : 5,
                  );
                }
                throw const FormatException('Unknown resource admission');
              }
              if (response.statusCode != 200 ||
                  response.contentLength != null &&
                      response.contentLength != descriptor.bytes) {
                await response.stream.listen((_) {}).cancel();
                if (response.statusCode == 401 || response.statusCode == 403) {
                  _resourceSessionRejected = true;
                  _poll?.cancel();
                }
                throw HttpException(
                  'Subtitle resource rejected: ${response.statusCode}',
                );
              }
              final bytes = BytesBuilder(copy: false);
              await for (final chunk in response.stream.timeout(
                const Duration(seconds: 8),
              )) {
                if (_disposed || generation != _resourceGeneration) {
                  throw const SubtitleResourceFetchCancelled();
                }
                if (bytes.length + chunk.length > descriptor.bytes) {
                  throw const FormatException('Oversized subtitle resource');
                }
                bytes.add(chunk);
              }
              downloadedBytes += bytes.length;
              return bytes.takeBytes();
            });
          } catch (error) {
            AppDiagnostics.instance.log('client_subtitle_resource_rejected', {
              'errorType': error.runtimeType.toString(),
            });
            if (_resourceSessionRejected) rethrow;
            if (error is _ResourceAdmissionDeferred) {
              deferredSeconds = math.max(deferredSeconds ?? 0, error.seconds);
            } else if (error is! SubtitleResourceFetchCancelled &&
                !_disposed &&
                generation == _resourceGeneration &&
                session == _session) {
              // A manifest-scoped terminal result must not be replayed when
              // another version receives a temporary admission response.
              _terminalResourceVersions.add(resourceVersion);
            }
            // One unavailable edition does not revoke another file explicitly
            // authorized by this same current manifest. Never retry here.
            if (_disposed || generation != _resourceGeneration) return;
            continue;
          }
          if (_disposed ||
              generation != _resourceGeneration ||
              !_variants.isCurrent(request)) {
            return;
          }
          final imdb = _programme?['imdbId'];
          if (imdb != null && imdb != resource.imdbId) {
            throw const FormatException('Subtitle film identity mismatch');
          }
          downloaded.add(resource);
          // Begin with the first validated file. Another provider's download
          // must not hold up local speech recognition or an existing lock.
          _downloadedResources = List.of(downloaded);
          _resourceAlignment.install(_downloadedResources);
          _resourceProofChanged();
          await _startResourceRecognition();
        }
        if (_disposed ||
            generation != _resourceGeneration ||
            session != _session) {
          return;
        }
        _downloadedResources = downloaded;
        _resourceAlignment.install(downloaded);
        if (deferredSeconds != null && _resourceAdmissionRetries < 2) {
          final wait = math.min(
            30,
            deferredSeconds * (1 << _resourceAdmissionRetries),
          );
          _resourceAdmissionRetries++;
          _resourceAdmissionRetry = Timer(Duration(seconds: wait), () {
            _resourceAdmissionRetry = null;
            if (_disposed ||
                generation != _resourceGeneration ||
                session != _session ||
                _resourceSessionRejected ||
                !_variants.isCurrent(request)) {
              return;
            }
            // Revalidate a fresh manifest before another GET. Never replay a
            // retained URL after withdrawal, a programme/track change or exit.
            _resourceSignature = null;
            unawaited(_refresh());
          });
        }
        AppDiagnostics.instance.log('client_subtitle_resources_ready', {
          'resources': downloaded.length,
          'downloads': _resourceCache.downloads,
          'memoryHits': _resourceCache.memoryHits,
          'diskHits': _resourceCache.diskHits,
        });
        _resourceProofChanged();
        await _startResourceRecognition();
        render();
      } catch (_) {
        if (!_disposed && generation == _resourceGeneration) {
          // Do not retry a rejected resource or switch endpoints. A new
          // manifest version or session is required to try it again.
          _rejectResources();
          _resourceSignature = signature;
        }
      } finally {
        if (generation == _resourceGeneration) _resourceLoading = false;
      }
    }());
  }

  void _cancelResourceAdmissionRetry() {
    _resourceAdmissionRetry?.cancel();
    _resourceAdmissionRetry = null;
    _resourceAdmissionSignature = null;
    _resourceAdmissionRetries = 0;
    _terminalResourceVersions.clear();
  }

  Future<void> _startResourceRecognition() async {
    if (_workerRetry?.isActive == true) return;
    try {
      await _startRecognitionIfReady();
    } catch (_) {
      // Worker availability is independent of immutable-file validation. Keep
      // the admitted file and use the existing bounded recognition retry.
      if (_disposed ||
          !_resourceAlignment.hasResources ||
          _resourceSessionRejected) {
        return;
      }
      _workerFailed = true;
      failed();
      _scheduleWorkerRetry();
    }
  }

  void _resourceProofChanged() {
    final proof = _resourceAlignment.proof;
    _localAlignmentActive = proof != null;
    _localSubtitleOffset = proof?.offset ?? 0;
    if (proof == null) {
      _resourceProofSignature = null;
      return;
    }
    final signature =
        '${proof.version}:${proof.rate.toStringAsFixed(4)}:${proof.offset.toStringAsFixed(2)}';
    if (signature == _resourceProofSignature) return;
    _resourceProofSignature = signature;
    AppDiagnostics.instance.log('client_local_subtitle_alignment', {
      'mode': 'resource-v1',
      'offsetSeconds': proof.offset,
      'rate': proof.rate,
      'anchors': proof.anchors,
      'windows': proof.windows,
      'spanSeconds': proof.span,
      'residualSeconds': proof.residual,
    });
  }

  void activate() {
    _active = true;
    render();
  }

  void render() {
    if (_disposed) return;
    final position = player.state.position.inMicroseconds / 1e6;
    final segment = segmentAt(position);
    final enabled = SubtitlePreferences.instance.enabled;
    final fresh = DateTime.now().difference(_lastResponse).inSeconds <= 15;
    text = '';
    if (!enabled) {
      phase = SubtitlePhase.idle;
    } else if (_playerProgrammeStale ||
        (_usesPlayerGuide &&
            _programme?['stopUtc'] is int &&
            (_programme!['stopUtc'] as int) <=
                DateTime.now().millisecondsSinceEpoch ~/ 1000)) {
      phase = SubtitlePhase.programmeUnavailable;
    } else if (!_clockAvailable) {
      phase = SubtitlePhase.clockUnavailable;
    } else if (segment?.ad == true ||
        sourceBoundaryBeforeAdvert(
          segmentAt(position + .25)?.sourceClock,
          position,
          advertWithinLookahead: segmentAt(position + 30)?.ad == true,
        )) {
      if (_resourceProtocol) _clearLocalAlignment();
      phase = SubtitlePhase.suspended;
    } else if (_resourceProtocol) {
      final stop = _programme?['stopUtc'];
      if (stop is! num ||
          DateTime.now().millisecondsSinceEpoch / 1000 >= stop) {
        _resourceAlignment.clearClock();
        phase = SubtitlePhase.programmeUnavailable;
      } else if (!_resourceAlignment.hasResources) {
        phase =
            _resourceState == 'pending' ||
                _resourceLoading ||
                _resourceAdmissionRetry?.isActive == true
            ? SubtitlePhase.searching
            : SubtitlePhase.unavailable;
      } else {
        if (_active &&
            player.state.playing &&
            !player.state.buffering &&
            !_variants.pending &&
            !_workerFailed) {
          text = _resourceAlignment.textAt(position);
        }
        final display = _resourceAlignment.displayLanguage;
        phase = !_resourceAlignment.locked
            ? SubtitlePhase.synchronizing
            : display == null
            ? SubtitlePhase.unavailable
            : display == 'en' &&
                  SubtitlePreferences.instance.language.tag != 'en'
            ? SubtitlePhase.englishFallback
            : SubtitlePhase.ready;
      }
    } else if (_workerFailed && !_transportLocked) {
      phase = _recoveryTimedOut
          ? SubtitlePhase.synchronizing
          : SubtitlePhase.serviceUnavailable;
    } else if (_variants.pending &&
        fresh &&
        phase != SubtitlePhase.serviceUnavailable &&
        phase != SubtitlePhase.programmeUnavailable) {
      phase = SubtitlePhase.synchronizing;
    } else if (fresh &&
        segment != null &&
        (segment.movieId == null ||
            segment.movieId == _programme?['movieId'])) {
      final at = position + _localSubtitleOffset;
      final window = _timeline?.windowAt(at);
      final pinned = _variants.pinnedId;
      final language = SubtitlePreferences.instance.language.tag;
      final selected =
          window?['asset'] == segment.asset &&
              window?['program'] ==
                  (_programme?['movieId'] ?? _programme?['key'])
          ? _timeline?.renderedLanguageAt(at, language, variantId: pinned)
          : null;
      if (selected != null &&
          _active &&
          player.state.playing &&
          !player.state.buffering) {
        text = _timeline!.textAt(at, language, variantId: pinned);
      }
      if (selected != null) {
        phase =
            pinned == null &&
                selected == 'en' &&
                subtitleLanguage(language) != 'en'
            ? SubtitlePhase.englishFallback
            : SubtitlePhase.ready;
      } else if (phase == SubtitlePhase.ready ||
          phase == SubtitlePhase.englishFallback ||
          window?['state'] == 'LOCKED') {
        phase = SubtitlePhase.synchronizing;
      }
    } else if (!fresh) {
      phase = SubtitlePhase.serviceUnavailable;
    }
    onChanged();
  }

  void clockUnavailable() {
    _clockAvailable = false;
    _transportLocked = false;
    _workerRetry?.cancel();
    _workerFailed = true;
    _timeline = null;
    _clearLocalAlignment();
    text = '';
    phase = SubtitlePhase.clockUnavailable;
    onChanged();
  }

  Future<void> _tick() async {
    if (_disposed || _sampling || !_active) return;
    _sampling = true;
    try {
      final native = _native;
      if (native == null) return;
      if (!_attached) {
        await native.command([
          'af',
          'add',
          '@$label:lavfi=[bobtv_pcm]:o=[threads=1]',
        ]);
        final filters = await native.getProperty('af');
        if (!filters.contains(label)) {
          throw StateError('Decoded audio tap unavailable');
        }
        _attached = true;
      }
      render();
      if (!_clockAvailable || !SubtitlePreferences.instance.enabled) return;
      if (_usesPlayerGuide && phase == SubtitlePhase.programmeUnavailable) {
        return;
      }
      // Capture continues while resources are being discovered. Recognition
      // remains bounded by the measured playback budget and window scheduler.
      if (!player.state.playing || player.state.buffering) return;
      final raw = await native.getProperty('af-metadata/$label');
      if (_disposed || raw.isEmpty) return;
      final metadata = jsonDecode(raw) as Map;
      final sequence = int.tryParse('${metadata['lavfi.bobtv_pcm.sequence']}');
      if (sequence == null || sequence == _sequence) return;
      _sequence = sequence;
      final start = double.parse('${metadata['lavfi.bobtv_pcm.start']}');
      final end = double.parse('${metadata['lavfi.bobtv_pcm.end']}');
      final nativeEpoch = int.parse('${metadata['lavfi.bobtv_pcm.epoch']}');
      final segment = segmentAt(math.max(0, end - .01));
      if (segment == null) return;
      // The same packet boundary that clears the renderer must also stop
      // movie observations before a lagging manifest labels the advert.
      if (!segment.ad &&
          sourceBoundaryBeforeAdvert(
            segment.sourceClock,
            end - .01,
            advertWithinLookahead: segmentAt(end + 30)?.ad == true,
          )) {
        return;
      }
      final ad =
          segment.ad ||
          segment.movieId != null && segment.movieId != _programme?['movieId'];
      final clock = segment.sourceClock;
      final signature = clock == null
          ? null
          : jsonEncode([
              clock['epoch'],
              clock['audioRemoved'],
              clock['videoRemoved'],
            ]);
      if ((_transportLocked ||
              _resourceProtocol && _resourceAlignment.locked) &&
          !ad &&
          _ad == false &&
          _asset == segment.asset &&
          signature != _clockSignature) {
        _transportLocked = false;
        _timeline = null;
        _clearLocalAlignment();
        text = '';
      }
      _clockSignature = signature;
      final audioTrackId = player.state.track.audio.id;
      if (_asset != segment.asset ||
          _ad != ad ||
          _nativeEpoch != nativeEpoch ||
          _audioTrackId != audioTrackId) {
        _epoch++;
        _asset = segment.asset;
        _ad = ad;
        _nativeEpoch = nativeEpoch;
        _audioTrackId = audioTrackId;
        _chunks.clear();
        _speechWindows.reset();
        _lastEnd = end;
        _lastAnalysisEnd = -1;
        _lastClockObservation = -1;
        _transportLocked = false;
        _timeline = null;
        _clearLocalAlignment();
        _resourceAlignment.setPlayback(_epoch, segment.asset, ad: ad);
        text = '';
        AppDiagnostics.instance.log('client_subtitle_boundary', {
          'epoch': _epoch,
          'asset': segment.asset,
          'ad': ad,
          'position': player.state.position.inMicroseconds / 1e6,
          'audioEnd': end,
          'sequence': segment.sequence,
          'segmentStart': segment.start,
          'segmentEnd': segment.end,
        });
        unawaited(
          _observe(
            math.max(0, segment.start),
            math.min(end, segment.end),
            [],
            _epoch,
            segment.asset,
            ad,
          ),
        );
        return;
      }
      if (!ad && end - _lastClockObservation >= 3) {
        _lastClockObservation = end;
        unawaited(
          _observe(
            math.max(segment.start, end - .05),
            end,
            [],
            _epoch,
            segment.asset,
            false,
          ),
        );
      }
      if (ad) return;
      final bytes = base64Decode(metadata['lavfi.bobtv_pcm.pcm'] as String);
      if (bytes.length > 64000 ||
          bytes.length.isOdd ||
          !start.isFinite ||
          !end.isFinite ||
          end < start) {
        return;
      }
      final begin = math.max(start, _lastEnd);
      final skip =
          ((begin - start) * 16000).round().clamp(0, bytes.length ~/ 2) * 2;
      if (skip < bytes.length) {
        _chunks.add((
          start: start + skip / 32000,
          bytes: Uint8List.sublistView(bytes, skip),
        ));
      }
      _lastEnd = end;
      // Bound decoder work on mobile while retaining overlapping dialogue.
      final aligned = _resourceProtocol
          ? _resourceAlignment.locked
          : _transportLocked;
      final reacquiring = _resourceProtocol
          ? !aligned
          : (_verifiedProgrammeClock || _variants.pending) && !aligned;
      // Start with one short sample. Keep the original overlap and
      // playback buffer checks while growing context on subsequent attempts.
      final minimum = aligned ? 12.0 : 4.0;
      // Fixed short recovery windows lose complete sentences and cue onsets.
      retainPcmContext(
        _chunks,
        end,
        mobile: Platform.isAndroid || Platform.isIOS,
        historySeconds: 64,
      );
      if (_workerFailed) return;
      final duration = _chunks.isEmpty ? 0.0 : end - _chunks.first.start;
      if (!_recognizing &&
          !_variants.awaitingRefresh &&
          duration >= minimum &&
          (!aligned || end - _lastAnalysisEnd >= 12) &&
          (_resourceProtocol
              ? _resourceAlignment.hasResources
              : _variants.hasResources)) {
        if (Platform.isAndroid || Platform.isIOS) {
          final buffered = double.tryParse(
            await native.getProperty('demuxer-cache-duration'),
          );
          final minimum = _playbackBudget.minimumSeconds(
            math.min(16.0, duration),
            cold: _coldRecognition,
          );
          final ready =
              buffered != null && buffered.isFinite && buffered >= minimum;
          if (_waitingForPlaybackBuffer == ready) {
            AppDiagnostics.instance.log('client_asr_playback_budget', {
              'deferred': !ready,
              'bufferSeconds': buffered,
              'minimumSeconds': minimum,
            });
          }
          _waitingForPlaybackBuffer = !ready;
          if (!ready) return;
        }
        // Expired display windows do not invalidate timestamped speech.
        // Until transport is verified, consume pending audio in capture order.
        final overlap = _playbackBudget.overlapSeconds(16);
        final next = _speechWindows.take(
          _chunks,
          minimumSeconds: minimum,
          minimumNewSeconds: aligned ? 4 : 2,
          followLive: aligned,
          maximumSeconds: 16,
          overlapSeconds: overlap,
        );
        if (next == null) return;
        AppDiagnostics.instance.log('client_asr_capture_plan', {
          'start': next.window.start,
          'end': next.window.end,
          'overlapSeconds': overlap,
          'verifiedTransport': _transportLocked,
          'droppedSeconds': next.droppedSeconds,
        });
        if (next.droppedSeconds > 0) {
          AppDiagnostics.instance.log('client_asr_window_overrun', {
            'epoch': _epoch,
            'droppedSeconds': next.droppedSeconds,
          });
        }
        _lastAnalysisEnd = end;
        unawaited(
          _recognize(
            _epoch,
            segment.asset,
            reacquiring: reacquiring,
            window: next.window,
          ),
        );
      }
    } catch (error) {
      AppDiagnostics.instance.log('client_asr_sample_error', {
        'errorType': error.runtimeType.toString(),
      });
      phase = SubtitlePhase.serviceUnavailable;
      onChanged();
    } finally {
      _sampling = false;
    }
  }

  Future<void> _observe(
    double start,
    double end,
    List<dynamic> words,
    int epoch,
    String asset,
    bool ad, {
    String? audioLanguage,
  }) async {
    if (_resourceProtocol ||
        _disposed ||
        epoch != _epoch ||
        _session == null ||
        _variants.awaitingRefresh) {
      return;
    }
    try {
      final serial = ++_serial;
      final request = _variants.request;
      final response = await _post('sessions/$_session/observations', {
        'source': _source,
        'programme': _programme,
        'programmeKey': _programme?['key'],
        'language': request.query['language'],
        'sourceClock': segmentAt(math.max(0, end - .01))?.sourceClock,
        'epoch': epoch,
        'asset': asset,
        'ad': ad,
        'start': math.max(0, start),
        'end': end,
        'position': player.state.position.inMicroseconds / 1e6,
        'words': words,
        if (audioLanguage != null && _audioLanguageSupported)
          'audioLanguage': audioLanguage,
        'serial': serial,
      });
      if (!_disposed && epoch == _epoch) {
        _accept(response, request, acknowledgesRequest: false);
      }
    } catch (error) {
      if (error is _ObservationRejected &&
          !_disposed &&
          epoch == _epoch &&
          !_polling) {
        // Revalidate the session via GET. Never replay a rejected observation.
        unawaited(_refresh());
      }
      AppDiagnostics.instance.log('client_subtitle_observation_error', {
        'errorType': error.runtimeType.toString(),
      });
    }
  }

  Future<Map<String, dynamic>?> _recognizeWithSystem(
    OfflineAsrRequest request,
    int epoch,
  ) async {
    final executable = ClientSubtitleRuntime.systemAsr;
    final locale = request.audioLocale;
    if (executable == null || locale == null) return null;
    if (_systemAsrRetry[locale]?.isAfter(DateTime.now()) ?? false) return null;
    Process? process;
    try {
      process = await Process.start(executable, [request.pcmPath, locale]);
      final stdout = process.stdout.transform(utf8.decoder).join();
      final stderr = process.stderr.drain<void>();
      final code = await process.exitCode.timeout(const Duration(seconds: 3));
      await stderr;
      final output = await stdout;
      if (code == 0 && output.isNotEmpty) {
        final result = jsonDecode(output) as Map<String, dynamic>;
        final words = result['words'] as List;
        if (words.any((word) => (word['probability'] as num) >= .65)) {
          return {'id': epoch, 'words': words, 'audioLanguage': locale};
        }
      }
    } catch (_) {
      if (process != null) {
        process.kill(ProcessSignal.sigkill);
        await process.exitCode;
      }
    }
    _systemAsrRetry[locale] = DateTime.now().add(const Duration(seconds: 30));
    return null;
  }

  Future<void> _recognize(
    int epoch,
    String asset, {
    required bool reacquiring,
    required PcmWindow window,
  }) async {
    _recognizing = true;
    File? file;
    try {
      if (_directory == null || _disposed || window.bytes.isEmpty) return;
      final start = window.start;
      final bytes = window.bytes;
      final directory = _directory!;
      await directory.create(recursive: true);
      if (_disposed) return;
      file = File('${directory.path}/window.pcm');
      final input = prepareRecognitionPcm(bytes);
      await file.writeAsBytes(input.bytes, flush: true);
      final rawLanguage = player.state.track.audio.language;
      final useCjkQa =
          ClientSubtitleRuntime.cjkQaModel != null &&
          _modelPath == ClientSubtitleRuntime.cjkQaModel;
      final hint = useCjkQa
          ? cjkQaAudioLocale(rawLanguage) ??
                (isUnspecifiedChineseSpeech(rawLanguage)
                    ? null
                    : subtitleLanguage(rawLanguage))
          : subtitleLanguage(rawLanguage);
      final trackId = player.state.track.audio.id;
      final timeout = reacquiring
          ? _playbackBudget.recoveryTimeoutSeconds(window.duration)
          : 40.0;
      final languageOwner = (epoch, trackId, _modelPath, rawLanguage);
      var workerLanguageMode = 'system';
      var languageEvidenceEligible = false;
      final response = Platform.isIOS
          ? <String, dynamic>{
              ...await IosNativeMedia.recognize(
                file.path,
                hint,
                id: _iosRecognitionId =
                    '$label-$epoch-${DateTime.now().microsecondsSinceEpoch}',
              ),
              'id': epoch,
            }
          : await recognizeOffline<Map<String, dynamic>>(
              (pcmPath: file.path, audioLocale: hint),
              isCurrent: () =>
                  !_disposed &&
                  epoch == _epoch &&
                  player.state.track.audio.id == trackId,
              system: (request) => _recognizeWithSystem(request, epoch),
              whisper: (request) {
                final future = _recognition = Completer<Map<String, dynamic>>();
                final legacy = _modelPath?.endsWith('.en-q5_1.bin') == true;
                var workerLanguage = legacy
                    ? null
                    : request.audioLocale?.split('-').first;
                languageEvidenceEligible =
                    !legacy &&
                    !useCjkQa &&
                    workerLanguage == null &&
                    EnglishAudioEvidence.metadataUnspecified(rawLanguage);
                if (languageEvidenceEligible) {
                  workerLanguage = _englishAudioEvidence.takeHint(
                    languageOwner,
                    window.start,
                    window.end,
                    streamLanguage: rawLanguage,
                  );
                  workerLanguageMode = workerLanguage == null
                      ? 'automatic'
                      : 'evidenceHint';
                } else {
                  _englishAudioEvidence.reset();
                  workerLanguageMode = legacy
                      ? 'legacyEnglish'
                      : workerLanguage == null
                      ? 'automatic'
                      : 'streamMetadata';
                }
                _worker!.stdin.writeln(
                  jsonEncode({
                    'path': request.pcmPath,
                    'id': epoch,
                    'audioLanguage': ?workerLanguage,
                  }),
                );
                return future.future.timeout(
                  Duration(milliseconds: (timeout * 1000).ceil()),
                );
              },
            );
      if (response == null ||
          _disposed ||
          epoch != _epoch ||
          player.state.track.audio.id != trackId) {
        return;
      }
      final words = response['words'] as List? ?? [];
      final dialogue = reliableDialogueWords(words);
      if (languageEvidenceEligible &&
          response['id'] == epoch &&
          player.state.track.audio.language == rawLanguage) {
        final languageWords = dialogue
            .where((w) => (w['end'] as num) <= window.duration)
            .toList();
        final span = languageWords.isEmpty
            ? 0.0
            : languageWords
                      .map((w) => (w['end'] as num).toDouble())
                      .reduce(math.max) -
                  languageWords
                      .map((w) => (w['start'] as num).toDouble())
                      .reduce(math.min);
        _englishAudioEvidence.record(
          languageOwner,
          automatic: workerLanguageMode == 'automatic',
          detectedLanguage: response['audioLanguage'] is String
              ? response['audioLanguage'] as String
              : null,
          reliableWords: languageWords.length,
          reliableSpan: span,
          start: window.start,
          end: window.end,
        );
      } else {
        _englishAudioEvidence.reset();
      }
      final seconds = response['processSeconds'];
      if (seconds is num) {
        _playbackBudget.record(window.duration, seconds.toDouble());
      }
      _workerFailures = 0;
      if (words.isNotEmpty) _coldRecognition = false;
      AppDiagnostics.instance.log('client_asr_window', {
        'epoch': epoch,
        'start': start,
        'end': start + bytes.length / 32000,
        'words': words.length,
        'reliableWords': dialogue.length,
        'languageMode': workerLanguageMode,
        'processSeconds': response['processSeconds'],
        'captureGapSeconds': window.gapSeconds,
        'pendingAudioSeconds': math.max(0, _lastEnd - window.end),
        'inputGain': input.gain,
        'error': response['error'],
        if (useCjkQa) 'detectedAudioLanguage': response['audioLanguage'],
      });
      final detected =
          response['audioLanguage'] ??
          (_modelPath?.endsWith('.en-q5_1.bin') == true &&
                  (hint == null || hint == 'en')
              ? 'en'
              : null);
      final audioLanguage =
          useCjkQa && (detected == 'yue' || detected == 'yue-HK')
          ? 'zh-TW'
          : detected == 'zh'
          ? (hint == 'zh-TW' ? 'zh-TW' : 'zh-CN')
          : subtitleLanguage(detected is String ? detected : null);
      if (!_disposed &&
          epoch == _epoch &&
          response['id'] == epoch &&
          (_resourceProtocol ||
              words.isEmpty ||
              audioLanguage == 'en' ||
              (_audioLanguageSupported && audioLanguage != null))) {
        final end = start + bytes.length / 32000;
        if (_resourceProtocol) {
          if (_ad == false && asset == _asset) {
            final spoken = resourceRecognitionLanguage(
              detected is String ? detected : null,
              audioLanguage,
            );
            if (spoken != null &&
                spoken != _resourceAudioLanguage &&
                dialogue.length >= 4) {
              _resourceAudioLanguage = spoken;
              final present = _downloadedResources.any(
                (r) =>
                    r.tracks.any((t) => t.language == spoken && !t.generated),
              );
              // Only a supported language enum is requested. No speech, PCM,
              // offsets or session observation is sent to obtain a missing track.
              if (!present) unawaited(_refresh());
            }
            _resourceAlignment.observe(
              words,
              start,
              end,
              epoch: epoch,
              asset: asset,
              audioLanguage: resourceRecognitionLanguage(
                detected is String ? detected : null,
                audioLanguage,
              ),
            );
            _resourceProofChanged();
            render();
          }
          return;
        }
        // Empty/effects-only windows consume capture time, never a text-match
        // request. The next overlapping window keeps collecting dialogue.
        final observation = alignmentObservation(
          words,
          dialogue,
          audioLanguage,
        );
        if (observation.isEmpty || _ad != false || asset != _asset) return;
        final sampleWindow = _timeline?.windowAt(start);
        if (sampleWindow?['asset'] == asset &&
            sampleWindow?['program'] ==
                (_programme?['movieId'] ?? _programme?['key'])) {
          final requested = subtitleLanguage(
            SubtitlePreferences.instance.language.tag,
          );
          final alignmentLanguage =
              _timeline!.renderedLanguageAt(
                start,
                requested ?? 'en',
                variantId: _variants.pinnedId,
              ) ??
              requested ??
              'en';
          final offset = _timeline!.estimateLocalOffset(
            observation,
            start,
            language: alignmentLanguage,
            variantId: _variants.pinnedId,
          );
          if (offset != null &&
              (!_localAlignmentActive ||
                  (offset - _localSubtitleOffset).abs() <= .35)) {
            // A single outlier cannot jump an already aligned caption.
            _localSubtitleOffset = _localAlignmentActive
                ? _localSubtitleOffset + (offset - _localSubtitleOffset) / 2
                : offset;
            _localAlignmentActive = true;
            AppDiagnostics.instance.log('client_local_subtitle_alignment', {
              'offsetSeconds': _localSubtitleOffset,
              'epoch': epoch,
            });
            render();
          }
        }
        // A local offset locates only the current bounded legacy window.
        // Its continuation needs a verified server transport clock, even if a
        // refresh cleared that optional offset. Resource-first returned above.
        if (_transportLocked) return;

        _lastSpeech = (
          start: start,
          end: end,
          words: observation,
          epoch: epoch,
          asset: asset,
          audioLanguage: audioLanguage,
          programmeKey: _programme?['key'],
        );
        await _observe(
          start,
          end,
          observation,
          epoch,
          asset,
          false,
          audioLanguage: audioLanguage,
        );
      }
    } catch (error) {
      _englishAudioEvidence.reset();
      _workerFailed = true;
      _recoveryTimedOut = reacquiring && error is TimeoutException;
      if (!_transportLocked) {
        _timeline = null;
        _clearLocalAlignment();
      }
      _worker?.kill();
      render();
      _scheduleWorkerRetry();
      AppDiagnostics.instance.log('client_asr_recognition_error', {
        'errorType': error.runtimeType.toString(),
      });
    } finally {
      _recognition = null;
      _iosRecognitionId = null;
      try {
        if (file != null && await file.exists()) await file.delete();
      } catch (_) {}
      _recognizing = false;
    }
  }

  Future<void> dispose() async {
    _disposed = true;
    _cancelResourceAdmissionRetry();
    _resourceGeneration++;
    _resourceAlignment.reject();
    _downloadedResources = [];
    _englishAudioEvidence.reset();
    final iosId = _iosRecognitionId;
    if (Platform.isIOS && iosId != null) {
      await IosNativeMedia.channel.invokeMethod<void>('cancelRecognition', {
        'id': iosId,
      });
    }
    _startupRetry?.cancel();
    _workerRetry?.cancel();
    _timer?.cancel();
    _poll?.cancel();
    _client.close();
    _worker?.kill();
    await _lines?.cancel();
    if (_attached) {
      try {
        await _native?.command(['af', 'remove', '@$label']);
      } catch (_) {}
    }
    try {
      await _directory?.delete(recursive: true);
    } catch (_) {}
    AppDiagnostics.instance.log('client_subtitle_traffic', {
      'uploadedTextBytes': uploadedBytes,
      'downloadedSubtitleBytes': downloadedBytes,
      'uploadedAudioBytes': 0,
      'serverVideoBytes': 0,
    });
  }
}
