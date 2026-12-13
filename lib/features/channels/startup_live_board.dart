import 'dart:async';
import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:media_kit/media_kit.dart';
import 'package:media_kit_video/media_kit_video.dart';

import '../../core/i18n/app_language.dart';
import '../../core/server_egress.dart';
import '../../data/datasources/local/database.dart' as db;
import '../../data/services/route_identity.dart';
import '../../data/services/public_inventory_policy.dart';

typedef LiveRecommendation = ({
  String name,
  String title,
  DateTime endsAt,
  List<String> routes,
});

Future<List<LiveRecommendation>> loadLiveRecommendations(
  db.AppDatabase database, {
  required bool allowSharedCatalog,
  String? Function(db.Channel)? resolveLocalEpg,
}) async {
  final client = ServerEgress.createClient();
  try {
    return await (() async {
      final request = await client.getUrl(
        Uri.parse(
          '${ServerEgress.origin}/api/v1/channel-catalog/live-recommendations',
        ),
      );
      request.followRedirects = false;
      final response = await request.close();
      if (response.statusCode != 200) return <LiveRecommendation>[];
      final bytes = <int>[];
      await for (final chunk in response) {
        if (bytes.length + chunk.length > 65536) return <LiveRecommendation>[];
        bytes.addAll(chunk);
      }
      final rows = (jsonDecode(utf8.decode(bytes)) as Map)['channels'] as List;
      const provider = 'bobtv-channel-catalog';
      String localId(Object? value) => '$provider:$value';
      final ranked = rows.take(50).whereType<Map>().toList();
      final candidatesByDigest = <String, List<db.Channel>>{};
      final allowedDigests = {
        for (final row in ranked)
          for (final route in (row['routes'] as List).take(3).whereType<Map>())
            if (route['digest'] is String) route['digest'] as String,
      };
      if (allowedDigests.isEmpty) return <LiveRecommendation>[];
      final providers = {
        for (final source in await database.getAllProviders())
          if (source.enabled &&
              ((source.id == provider && allowSharedCatalog) ||
                  !sharedInventoryProviderIds.contains(source.id)))
            source.id,
      };
      final blocked = {
        ...await database.getBlockedStreamUrls(),
        ...(await database.pendingSharedRemovedUrls()).map(canonicalRouteUrl),
      };
      final retired = await database.getRetiredChannelIds();
      for (final channel in await database.getAllChannels()) {
        if (!providers.contains(channel.providerId) ||
            channel.hidden ||
            retired.contains(channel.id) ||
            channel.streamUrl.isEmpty) {
          continue;
        }
        final url = canonicalRouteUrl(channel.streamUrl);
        if (blocked.contains(url)) continue;
        final digest = sha256.convert(utf8.encode(url)).toString();
        if (allowedDigests.contains(digest)) {
          (candidatesByDigest[digest] ??= []).add(channel);
        }
      }
      final matched = candidatesByDigest.values
          .expand((items) => items)
          .toList();
      final mappings = {
        for (final c in matched) c.id: resolveLocalEpg?.call(c) ?? c.tvgId,
        for (final m in await database.getMappingsForChannelIds(
          matched.map((c) => c.id).toSet(),
        ))
          m.channelId: m.epgChannelId,
      };
      final enabled = (await database.getAllEpgSources())
          .where((s) => s.enabled)
          .map((s) => s.id)
          .toSet();
      final epgIds = mappings.values.whereType<String>().toSet().toList();
      if (epgIds.isEmpty) return <LiveRecommendation>[];
      final now = DateTime.now();
      final programmes = {
        for (final item in await database.getNowPlaying(epgIds))
          if (enabled.contains(item.sourceId) &&
              item.title.trim().isNotEmpty &&
              item.stop.isAfter(now.add(const Duration(seconds: 20))))
            item.epgChannelId: item,
      };
      final recommendations = <LiveRecommendation>[];
      final used = <String>{};
      final usedRoutes = <String>{};
      for (final row in ranked) {
        final channelId = row['channelId'];
        if (channelId is! String || !used.add(channelId)) continue;
        db.EpgProgramme? programme;
        String? name;
        final routes = <String>[];
        for (final route in (row['routes'] as List).take(3).whereType<Map>()) {
          if (usedRoutes.contains(route['digest'])) continue;
          for (final channel
              in candidatesByDigest[route['digest']] ?? const <db.Channel>[]) {
            if (channel.providerId == provider &&
                channel.id != localId(route['id'])) {
              continue;
            }
            final item = programmes[mappings[channel.id]];
            if (item == null ||
                (programme != null && programme.id != item.id)) {
              continue;
            }
            final uri = Uri.tryParse(channel.streamUrl);
            if (uri == null ||
                !{'http', 'https'}.contains(uri.scheme) ||
                uri.host.isEmpty ||
                uri.userInfo.isNotEmpty) {
              continue;
            }
            programme = item;
            name ??= channel.name;
            if (!routes.contains(channel.streamUrl)) {
              routes.add(channel.streamUrl);
            }
            break;
          }
        }
        if (programme != null && name != null) {
          usedRoutes.addAll(
            routes.map(
              (url) => sha256
                  .convert(utf8.encode(canonicalRouteUrl(url)))
                  .toString(),
            ),
          );
          recommendations.add((
            name: name,
            title: programme.title,
            endsAt: programme.stop,
            routes: routes,
          ));
        }
        if (recommendations.length == 5) break;
      }
      return recommendations;
    })().timeout(const Duration(seconds: 8));
  } catch (_) {
    return [];
  } finally {
    client.close(force: true);
  }
}

bool livePreviewIsReady({
  required bool firstFrame,
  required bool playing,
  required bool buffering,
  required bool hasAudio,
  required Duration stableFor,
  required bool advancing,
  required double bufferedSeconds,
}) =>
    firstFrame &&
    playing &&
    !buffering &&
    hasAudio &&
    advancing &&
    bufferedSeconds >= 1.5 &&
    stableFor >= const Duration(milliseconds: 750);

T? nextReadyLivePreview<T>(List<T> ranked, T current, Set<T> ready) {
  final index = ranked.indexOf(current);
  for (var step = 1; step < ranked.length; step++) {
    final candidate = ranked[(index + step) % ranked.length];
    if (ready.contains(candidate)) return candidate;
  }
  return null;
}

class _LivePreview {
  _LivePreview(this.item)
    : player = Player(
        configuration: const PlayerConfiguration(
          muted: true,
          title: 'BobTV',
          bufferSize: 8 * 1024 * 1024,
        ),
      ) {
    video = VideoController(
      player,
      configuration: const VideoControllerConfiguration(
        width: 480,
        height: 270,
      ),
    );
  }
  final LiveRecommendation item;
  final Player player;
  late final VideoController video;
  var closed = false;
  final _clock = Stopwatch()..start();
  Duration _lastPosition = Duration.zero;
  Duration? _lastAdvance;

  bool samplePlayback() {
    if (!healthy) return false;
    final position = player.state.position;
    if (position > _lastPosition) _lastAdvance = _clock.elapsed;
    _lastPosition = position;
    return _lastAdvance != null &&
        _clock.elapsed - _lastAdvance! < const Duration(seconds: 2);
  }

  bool get healthy {
    if (closed || !item.endsAt.isAfter(DateTime.now())) return false;
    final state = player.state;
    return state.playing &&
        !state.buffering &&
        (state.width ?? 0) > 0 &&
        (state.height ?? 0) > 0 &&
        (state.audioParams.sampleRate ?? 0) > 0;
  }

  Future<bool> warm(String url, bool Function() active) async {
    var firstFrame = false;
    unawaited(
      video.waitUntilFirstFrameRendered.then<void>(
        (_) => firstFrame = true,
        onError: (Object _) {},
      ),
    );
    try {
      await player.setVolume(0);
      if (closed || !active()) return false;
      final native = player.platform;
      if (native is! NativePlayer) return false;
      await native.setProperty('cache', 'yes');
      await native.setProperty('cache-secs', '8');
      if (closed || !active()) return false;
      await player
          .open(
            Media(
              ServerEgress.mediaUrl(url),
              httpHeaders: ServerEgress.mediaHeaders(url),
            ),
          )
          .timeout(const Duration(seconds: 4));
      final clock = Stopwatch()..start();
      Duration? since;
      var last = player.state.position;
      while (!closed &&
          active() &&
          clock.elapsed < const Duration(seconds: 5)) {
        await Future<void>.delayed(const Duration(milliseconds: 250));
        if (closed || !active()) return false;
        final position = player.state.position;
        final advancing = position > last;
        last = position;
        since = healthy && advancing ? since ?? clock.elapsed : null;
        if (since == null ||
            clock.elapsed - since < const Duration(milliseconds: 750)) {
          continue;
        }
        final cache =
            double.tryParse(
              await native
                  .getProperty('demuxer-cache-duration')
                  .timeout(const Duration(seconds: 1)),
            ) ??
            0;
        if (closed || !active()) return false;
        if (livePreviewIsReady(
          firstFrame: firstFrame,
          playing: healthy,
          buffering: player.state.buffering,
          hasAudio: (player.state.audioParams.sampleRate ?? 0) > 0,
          stableFor: clock.elapsed - since,
          advancing: advancing,
          bufferedSeconds: cache,
        )) {
          return samplePlayback();
        }
      }
    } catch (_) {
      // Next approved route may work on the current network.
    }
    return false;
  }

  Future<void> volume(double level) async {
    if (!closed) await player.setVolume(level);
  }

  Future<void> close() async {
    if (closed) return;
    closed = true;
    await player.dispose();
  }
}

Future<void> showStartupLiveBoard(
  BuildContext context,
  List<LiveRecommendation> candidates, {
  required bool Function() active,
  required double Function() audioLevel,
  required Player mainPlayer,
}) async {
  if (candidates.length < 2) return;
  var cancelled = false;
  var cursor = 0;
  final pool = <_LivePreview>{};
  final live = ValueNotifier<List<_LivePreview>>([]);
  final buffered = Completer<void>();
  final deadline = Stopwatch()..start();
  NativePlayer? mutedMain;
  var previewAudioAllowed = false;
  bool allowed() => !cancelled && active();
  Future<void> warmSlot() async {
    while (allowed() &&
        cursor < candidates.length &&
        deadline.elapsed < const Duration(seconds: 14)) {
      final item = candidates[cursor++];
      for (final url in item.routes) {
        if (!allowed() || deadline.elapsed >= const Duration(seconds: 14)) {
          return;
        }
        final preview = _LivePreview(item);
        pool.add(preview);
        if (await preview.warm(url, allowed) && allowed()) {
          final ready = [...live.value, preview]
            ..sort(
              (a, b) => candidates
                  .indexOf(a.item)
                  .compareTo(candidates.indexOf(b.item)),
            );
          live.value = ready;
          if (ready.length >= 2 && !buffered.isCompleted) buffered.complete();
          return;
        }
        await preview.close();
        pool.remove(preview);
      }
    }
  }

  final warmers = Future.wait(
    List.generate(
      candidates.length.clamp(1, 3),
      (_) => warmSlot().catchError((Object _) {}),
    ),
  );
  try {
    await Future.any([
      buffered.future,
      warmers,
    ]).timeout(const Duration(seconds: 14));
    if (!context.mounted ||
        !allowed() ||
        ModalRoute.of(context)?.isCurrent != true ||
        live.value.where((p) => p.samplePlayback()).length < 2) {
      return;
    }
    final main = mainPlayer.platform;
    if (audioLevel() > 0 && main is NativePlayer) {
      try {
        final previous = await main
            .getProperty('mute')
            .timeout(const Duration(seconds: 1));
        if (previous == 'no' && allowed()) {
          await main.setProperty('mute', 'yes');
          mutedMain = main;
          previewAudioAllowed = true;
        }
      } catch (_) {
        // Failed audio focus leaves the preview silent.
      }
    }
    if (!context.mounted ||
        !allowed() ||
        ModalRoute.of(context)?.isCurrent != true ||
        live.value.where((p) => p.samplePlayback()).length < 2) {
      return;
    }
    final navigator = Navigator.of(context, rootNavigator: true);
    if (!navigator.mounted) return;
    final route = DialogRoute<void>(
      context: context,
      themes: InheritedTheme.capture(from: context, to: navigator.context),
      builder: (_) => _LiveBoard(
        live: live,
        audioLevel: () => previewAudioAllowed ? audioLevel() : 0,
        active: active,
      ),
    );
    await navigator.push(route);
    // The outgoing texture remains mounted through the dismiss transition.
    await route.completed;
  } on TimeoutException {
    // Keep the normal startup path when the preview deadline expires.
  } finally {
    cancelled = true;
    await Future.wait(
      pool.toList().map((preview) => preview.close().catchError((Object _) {})),
    );
    if (mutedMain != null) {
      try {
        await mutedMain.setProperty('mute', 'no');
      } catch (_) {
        // The main player may have been closed by the application.
      }
    }
    await warmers.catchError((Object _) => <void>[]);
    live.dispose();
  }
}

class _LiveBoard extends StatefulWidget {
  const _LiveBoard({
    required this.live,
    required this.audioLevel,
    required this.active,
  });
  final ValueNotifier<List<_LivePreview>> live;
  final double Function() audioLevel;
  final bool Function() active;

  @override
  State<_LiveBoard> createState() => _LiveBoardState();
}

class _LiveBoardState extends State<_LiveBoard> with WidgetsBindingObserver {
  static const slotTime = Duration(seconds: 7);
  final clock = Stopwatch()..start();
  late _LivePreview current;
  Timer? timer;
  Duration shownAt = Duration.zero;
  bool muted = false;
  bool closing = false;
  Duration lastPosition = Duration.zero;
  Duration lastAdvance = Duration.zero;
  double? lastVolume;
  Future<void> audioWork = Future<void>.value();

  void _setAudio(_LivePreview target, double volume) {
    audioWork = audioWork
        .then((_) => target.volume(volume))
        .catchError((Object _) {});
  }

  @override
  void initState() {
    super.initState();
    current = widget.live.value.firstWhere(
      (item) => item.samplePlayback(),
      orElse: () => widget.live.value.first,
    );
    WidgetsBinding.instance.addObserver(this);
    _applyAudio();
    timer = Timer.periodic(const Duration(milliseconds: 250), (_) => _tick());
  }

  void _applyAudio() {
    final volume = muted || !current.healthy ? 0.0 : widget.audioLevel();
    if (volume == lastVolume) return;
    lastVolume = volume;
    _setAudio(current, volume);
  }

  void _tick() {
    if (!mounted || closing) return;
    if (!widget.active()) {
      _dismiss();
      return;
    }
    final position = current.player.state.position;
    if (position > lastPosition) lastAdvance = clock.elapsed;
    lastPosition = position;
    final readyNow = widget.live.value
        .where((item) => item.samplePlayback())
        .toSet();
    final stalled = !readyNow.contains(current);
    if (stalled || clock.elapsed - shownAt >= slotTime) {
      final next = nextReadyLivePreview(widget.live.value, current, readyNow);
      if (next != null) {
        _setAudio(current, 0);
        setState(() {
          current = next;
          lastVolume = null;
          lastPosition = next.player.state.position;
          lastAdvance = shownAt = clock.elapsed;
        });
      }
    }
    _applyAudio();
    if (clock.elapsed >= const Duration(seconds: 35) ||
        !current.item.endsAt.isAfter(DateTime.now()) ||
        (stalled && clock.elapsed - lastAdvance > const Duration(seconds: 3))) {
      _dismiss();
    } else {
      setState(() {});
    }
  }

  void _dismiss() {
    if (!mounted || closing) return;
    closing = true;
    _setAudio(current, 0);
    if (ModalRoute.of(context)?.isCurrent == true) Navigator.of(context).pop();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      _dismiss();
    }
  }

  @override
  void dispose() {
    timer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    _setAudio(current, 0);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    String t(String value) => AppMessages.text(context, value);
    final progress =
        ((clock.elapsed - shownAt).inMilliseconds / slotTime.inMilliseconds)
            .clamp(0.0, 1.0);
    return Dialog(
      insetPadding: const EdgeInsets.all(20),
      clipBehavior: Clip.antiAlias,
      backgroundColor: colors.surface,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(24)),
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 620),
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(22, 8, 8, 8),
                child: Row(
                  children: [
                    Icon(Icons.live_tv, color: colors.primary),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Text(t('正在直播'), style: theme.textTheme.titleLarge),
                    ),
                    IconButton(
                      tooltip: t(muted ? '取消静音' : '静音'),
                      onPressed: widget.audioLevel() == 0
                          ? null
                          : () {
                              setState(() => muted = !muted);
                              _applyAudio();
                            },
                      icon: Icon(
                        muted || widget.audioLevel() == 0
                            ? Icons.volume_off
                            : Icons.volume_up,
                      ),
                    ),
                    IconButton(
                      tooltip: t('关闭'),
                      onPressed: _dismiss,
                      icon: const Icon(Icons.close),
                    ),
                  ],
                ),
              ),
              ClipRect(
                child: AnimatedSwitcher(
                  duration: const Duration(milliseconds: 430),
                  transitionBuilder: (child, animation) =>
                      FadeTransition(opacity: animation, child: child),
                  child: Column(
                    key: ObjectKey(current),
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      AspectRatio(
                        aspectRatio: 16 / 9,
                        child: Video(
                          controller: current.video,
                          controls: NoVideoControls,
                          wakelock: false,
                          fit: BoxFit.contain,
                        ),
                      ),
                      Padding(
                        padding: const EdgeInsets.fromLTRB(22, 16, 22, 18),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              current.item.name,
                              style: theme.textTheme.labelLarge?.copyWith(
                                color: colors.primary,
                              ),
                            ),
                            const SizedBox(height: 4),
                            Text(
                              current.item.title,
                              maxLines: 2,
                              overflow: TextOverflow.ellipsis,
                              style: theme.textTheme.headlineSmall?.copyWith(
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              LinearProgressIndicator(value: progress, minHeight: 3),
            ],
          ),
        ),
      ),
    );
  }
}
