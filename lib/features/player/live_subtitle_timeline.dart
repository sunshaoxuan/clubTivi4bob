import 'subtitle_policy.dart';

class LiveSubtitleTimeline {
  LiveSubtitleTimeline(this.session, this.source, this.windows);
  final String session;
  final String source;
  final List<Map<String, dynamic>> windows;

  factory LiveSubtitleTimeline.decode(
    Map<String, dynamic> data, {
    required String session,
    required String source,
  }) {
    if (data['session'] != session || data['source'] != source) {
      throw const FormatException('Subtitle session identity mismatch');
    }
    if (data['windows'] is! List || (data['windows'] as List).length > 5000) {
      throw const FormatException('Invalid subtitle window count');
    }
    final windows = (data['windows'] as List)
        .map((w) => Map<String, dynamic>.from(w as Map))
        .toList();
    double end = -double.infinity;
    var cueCount = 0;
    for (final window in windows) {
      final start = (window['start'] as num).toDouble();
      final nextEnd = (window['end'] as num).toDouble();
      if (!start.isFinite ||
          !nextEnd.isFinite ||
          start < end ||
          nextEnd <= start) {
        throw const FormatException('Invalid subtitle timeline');
      }
      end = nextEnd;
      if (window['state'] != 'LOCKED') continue;
      final tracks = window['tracks'];
      if (tracks is! List || tracks.length > 32) {
        throw const FormatException('Invalid subtitle tracks');
      }
      for (final track in tracks) {
        if (track is! Map ||
            track['cues'] is! List ||
            (track['language'] != null && track['language'] is! String)) {
          throw const FormatException('Invalid subtitle track');
        }
        for (final cue in track['cues'] as List) {
          if (++cueCount > 20000 ||
              cue is! Map ||
              cue['start'] is! num ||
              cue['end'] is! num ||
              !(cue['start'] as num).isFinite ||
              !(cue['end'] as num).isFinite ||
              (cue['end'] as num) <= (cue['start'] as num) ||
              cue['text'] is! String ||
              (cue['text'] as String).length > 8192) {
            throw const FormatException('Invalid subtitle cue');
          }
        }
      }
    }
    return LiveSubtitleTimeline(session, source, windows);
  }

  Map<String, dynamic>? windowAt(double position) {
    if (!position.isFinite) return null;
    return windows
        .where(
          (w) =>
              position >= (w['start'] as num) && position < (w['end'] as num),
        )
        .firstOrNull;
  }

  String? variantLanguageAt(double position, String id) {
    final window = windowAt(position);
    if (window?['state'] != 'LOCKED') return null;
    for (final track
        in (window?['tracks'] as List? ?? const []).whereType<Map>()) {
      if (track['variantId'] == id && track['verified'] == true) {
        return track['language'] as String?;
      }
    }
    return null;
  }

  /// Returns the verified track language that textAt would render at this position.
  /// It intentionally shares the same fallback policy as textAt.
  String? renderedLanguageAt(
    double position,
    String language, {
    String? variantId,
  }) {
    final window = windowAt(position);
    if (window == null ||
        window['state'] != 'LOCKED' ||
        (window['program'] as String? ?? '').isEmpty ||
        (window['asset'] as String? ?? '').isEmpty) {
      return null;
    }
    final tracks = (window['tracks'] as List? ?? const []).map(
      (t) => Map<String, dynamic>.from(t as Map),
    );
    bool usable(Map<String, dynamic> track) =>
        track['verified'] == true &&
        (track['cues'] as List? ?? const []).isNotEmpty;
    final track = variantId == null
        ? selectSubtitle(
            tracks,
            language,
            language: (track) => track['language'] as String?,
            usable: usable,
          )
        : tracks
              .where(
                (track) => track['variantId'] == variantId && usable(track),
              )
              .firstOrNull;
    return subtitleLanguage(track?['language'] as String?);
  }

  /// Whether this snapshot contains at least one verified, renderable track.
  /// A candidate returned by discovery is only metadata. Recognition must wait
  /// until the downloaded timeline has a usable track and cue text.
  bool hasRenderableTrack(String language, {String? variantId}) {
    for (final window in windows) {
      if (window['state'] != 'LOCKED' ||
          (window['program'] as String? ?? '').isEmpty ||
          (window['asset'] as String? ?? '').isEmpty) {
        continue;
      }
      final tracks = (window['tracks'] as List? ?? const [])
          .whereType<Map>()
          .map((track) => Map<String, dynamic>.from(track));
      bool usable(Map<String, dynamic> track) =>
          track['verified'] == true &&
          (track['cues'] as List? ?? const []).any(
            (cue) =>
                cue is Map &&
                cue['text'] is String &&
                (cue['text'] as String).trim().isNotEmpty,
          );
      final selected = variantId == null
          ? selectSubtitle(
              tracks,
              language,
              language: (track) => track['language'] as String?,
              usable: usable,
            )
          : tracks
                .where(
                  (track) => track['variantId'] == variantId && usable(track),
                )
                .firstOrNull;
      if (selected != null) return true;
    }
    return false;
  }

  /// Evaluated against decoded playback time, never against the network edge.
  /// Each interval must carry its own confirmed programme and source asset.
  String textAt(double position, String language, {String? variantId}) {
    if (!position.isFinite) return '';
    for (final window in windows) {
      if (position < (window['start'] as num) ||
          position >= (window['end'] as num)) {
        continue;
      }
      if (window['state'] != 'LOCKED' ||
          (window['program'] as String? ?? '').isEmpty ||
          (window['asset'] as String? ?? '').isEmpty) {
        return '';
      }
      final tracks = (window['tracks'] as List? ?? const []).map(
        (t) => Map<String, dynamic>.from(t as Map),
      );
      bool usable(Map<String, dynamic> track) =>
          track['verified'] == true &&
          (track['cues'] as List? ?? const []).isNotEmpty;
      final track = variantId == null
          ? selectSubtitle(
              tracks,
              language,
              language: (track) => track['language'] as String?,
              usable: usable,
            )
          : tracks
                .where(
                  (track) => track['variantId'] == variantId && usable(track),
                )
                .firstOrNull;
      if (track == null) return '';
      final text = <String>[];
      for (final raw in track['cues'] as List) {
        final cue = raw as Map;
        final start = (cue['start'] as num).toDouble();
        final end = (cue['end'] as num).toDouble();
        if (start.isFinite &&
            end.isFinite &&
            position >= start &&
            position < end) {
          final value = cue['text'];
          if (value is String && value.trim().isNotEmpty) {
            text.add(value.trim());
          }
        }
      }
      return text.join('\n');
    }
    return '';
  }

  /// Finds a local playback offset from ASR word timestamps and downloaded cues.
  /// Returns null until one unique ordered four-word anchor is available.
  double? estimateLocalOffset(
    List<dynamic> words,
    double windowStart, {
    String? language,
    String? variantId,
  }) {
    final spoken = <({String token, double at})>[];
    for (final raw in words) {
      if (raw is! Map || raw['word'] is! String || raw['start'] is! num) {
        continue;
      }
      final token = _tokens(raw['word'] as String);
      for (final part in token) {
        spoken.add((
          token: part,
          at: windowStart + (raw['start'] as num).toDouble(),
        ));
      }
    }
    if (spoken.length < 4) return null;
    final offsets = <double>[];
    for (final window in windows.where(
      (w) =>
          w['state'] == 'LOCKED' &&
          w['start'] is num &&
          w['end'] is num &&
          windowStart >= (w['start'] as num).toDouble() &&
          windowStart < (w['end'] as num).toDouble(),
    )) {
      for (final track in (window['tracks'] as List? ?? const [])) {
        if (track is! Map || track['verified'] != true) continue;
        if (variantId != null && track['variantId'] != variantId) continue;
        if (variantId == null &&
            language != null &&
            subtitleLanguage(track['language'] as String?) != language) {
          continue;
        }
        for (final raw in (track['cues'] as List? ?? const [])) {
          if (raw is! Map || raw['text'] is! String || raw['start'] is! num) {
            continue;
          }
          final cueTokens = _tokens(raw['text'] as String);
          if (cueTokens.length < 4) continue;
          for (var i = 0; i <= cueTokens.length - 4; i++) {
            // Only a cue prefix has a known timestamp. A later phrase would
            // require word-level cue timing, so fail closed instead.
            if (i != 0) continue;
            final anchor = cueTokens.sublist(i, i + 4);
            for (var j = 0; j <= spoken.length - 4; j++) {
              if (List.generate(4, (k) => spoken[j + k].token).join(' ') !=
                  anchor.join(' ')) {
                continue;
              }
              final span = spoken[j + 3].at - spoken[j].at;
              if (span < 0 || span > 8) continue;
              final cueStart = (raw['start'] as num).toDouble();
              offsets.add(cueStart - spoken[j].at);
            }
          }
        }
      }
    }
    if (offsets.length != 1) return null;
    final offset = offsets.single;
    return offset.isFinite && offset.abs() <= 12 ? offset : null;
  }

  static List<String> _tokens(String text) {
    final tokens = <String>[];
    final ascii = StringBuffer();
    void flushAscii() {
      if (ascii.isNotEmpty) {
        tokens.add(ascii.toString().toLowerCase());
        ascii.clear();
      }
    }

    for (final rune in text.runes) {
      final isAsciiLetterOrDigit =
          (rune >= 0x30 && rune <= 0x39) ||
          (rune >= 0x41 && rune <= 0x5a) ||
          (rune >= 0x61 && rune <= 0x7a);
      if (isAsciiLetterOrDigit || (rune == 0x27 && ascii.isNotEmpty)) {
        ascii.writeCharCode(rune);
        continue;
      }
      flushAscii();
      // Preserve the scripts supported by subtitleLanguage. Character-level
      // tokens let ASR phrases and unspaced CJK cues share one comparison.
      final isCjk =
          (rune >= 0x3040 && rune <= 0x30ff) ||
          (rune >= 0x3400 && rune <= 0x9fff) ||
          (rune >= 0xac00 && rune <= 0xd7af);
      if (isCjk) tokens.add(String.fromCharCode(rune));
    }
    flushAscii();
    return tokens;
  }
}
