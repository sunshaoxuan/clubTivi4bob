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
  /// Only independent, consistent cue prefixes may corroborate one another.
  double? estimateLocalOffset(
    List<dynamic> words,
    double windowStart, {
    String? language,
    String? variantId,
  }) {
    final spoken = <({String token, double at, bool reliable})>[];
    for (final raw in words) {
      if (raw is! Map || raw['word'] is! String || raw['start'] is! num) {
        continue;
      }
      final token = _tokens(raw['word'] as String);
      for (final part in token) {
        spoken.add((
          token: part,
          reliable:
              !raw.containsKey('probability') ||
              (raw['probability'] is num &&
                  raw['probability'] >= .65 &&
                  raw['probability'] <= 1),
          at: windowStart + (raw['start'] as num).toDouble(),
        ));
      }
    }
    if (spoken.length < 4) return null;
    final window = windowAt(windowStart);
    if (window == null ||
        window['state'] != 'LOCKED' ||
        (window['program'] as String? ?? '').isEmpty ||
        (window['asset'] as String? ?? '').isEmpty) {
      return null;
    }
    final tracks = (window['tracks'] as List).whereType<Map>();
    bool usable(Map t) =>
        t['verified'] == true && (t['cues'] as List).isNotEmpty;
    final track = variantId == null
        ? selectSubtitle(
            tracks,
            language ?? 'en',
            language: (t) => t['language'] as String?,
            usable: usable,
          )
        : tracks
              .where((t) => usable(t) && t['variantId'] == variantId)
              .firstOrNull;
    if (track == null) return null;
    final phrases = <String, List<int>>{};
    for (var j = 0; j + 4 <= spoken.length; j++) {
      final key = spoken.skip(j).take(4).map((w) => w.token).join(' ');
      (phrases[key] ??= []).add(j);
    }
    final offsets = <double>[];
    var lastIndex = -4;
    double? lastCue;
    for (final cue in track['cues'] as List) {
      final tokens = _tokens(cue['text'] as String);
      if (tokens.length < 4) continue;
      final hits = phrases[tokens.take(4).join(' ')];
      if (hits == null) continue;
      if (hits.length != 1) return null;
      final j = hits.single;
      final cueStart = (cue['start'] as num).toDouble();
      final at = spoken[j].at;
      if (spoken.skip(j).take(4).any((w) => !w.reliable)) continue;
      if (j < lastIndex + 4 ||
          (lastCue != null && cueStart <= lastCue) ||
          !at.isFinite ||
          at < windowStart ||
          spoken[j + 3].at - at > 8 ||
          spoken[j + 3].at >= (window['end'] as num)) {
        return null;
      }
      for (var k = j + 1; k < j + 4; k++) {
        if (!spoken[k].at.isFinite || spoken[k].at < spoken[k - 1].at) {
          return null;
        }
      }
      final offset = cueStart - at;
      if (!offset.isFinite || offset.abs() > 12) return null;
      offsets.add(offset);
      lastIndex = j;
      lastCue = cueStart;
    }
    if (offsets.isEmpty) return null;
    offsets.sort();
    if (offsets.last - offsets.first > .35) return null;
    return (offsets[(offsets.length - 1) ~/ 2] + offsets[offsets.length ~/ 2]) /
        2;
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
