import 'dart:math' as math;

import 'local_subtitle_resources.dart';
import 'subtitle_policy.dart';

List<String> subtitleAnchorTokens(String value) {
  final result = <String>[];
  final word = StringBuffer();
  void flush() {
    if (word.isNotEmpty) {
      result.add(word.toString().toLowerCase());
      word.clear();
    }
  }

  for (final rune in value.runes) {
    if ((rune >= 48 && rune <= 57) ||
        (rune >= 65 && rune <= 90) ||
        (rune >= 97 && rune <= 122) ||
        (rune >= 0x00c0 && rune <= 0x024f) ||
        (rune == 39 && word.isNotEmpty)) {
      word.writeCharCode(rune);
      continue;
    }
    flush();
    if ((rune >= 0x3040 && rune <= 0x30ff) ||
        (rune >= 0x3400 && rune <= 0x9fff) ||
        (rune >= 0xac00 && rune <= 0xd7af)) {
      result.add(String.fromCharCode(rune));
    }
  }
  flush();
  return result;
}

typedef _Token = ({String text, double at, double probability});
typedef _Anchor = ({int cue, double media, double subtitle, double window});
typedef _Speech = ({
  double start,
  double end,
  List<dynamic> words,
  String? language,
});

class LocalAlignmentProof {
  const LocalAlignmentProof(
    this.resourceId,
    this.version,
    this.rate,
    this.offset,
    this.anchors,
    this.windows,
    this.span,
    this.residual,
  );
  final String resourceId, version;
  final double rate, offset, span, residual;
  final int anchors, windows;
}

class _EditionClock {
  _EditionClock(this.resource) {
    for (final cue in resource.reference.cues) {
      final words = subtitleAnchorTokens(cue.text);
      if (words.length < 4) continue;
      prefixes.putIfAbsent(words.take(4).join(' '), () => []).add(cue);
    }
  }
  final DownloadedSubtitleResource resource;
  final prefixes = <String, List<LocalSubtitleCue>>{};
  final points = <_Anchor>[];
  LocalAlignmentProof? proof;

  void clear() {
    points.clear();
    proof = null;
  }

  void accept(_Speech speech) {
    if (speech.language != resource.descriptor.sourceLanguage) return;
    final tokens = <_Token>[];
    for (final row in speech.words) {
      if (row is! Map ||
          row['word'] is! String ||
          row['start'] is! num ||
          row['probability'] is! num ||
          (row['word'] as String).length > 200) {
        return;
      }
      final at = (row['start'] as num).toDouble();
      final probability = (row['probability'] as num).toDouble();
      if (!at.isFinite ||
          at < 0 ||
          at > speech.end - speech.start + .5 ||
          !probability.isFinite ||
          probability < 0 ||
          probability > 1) {
        return;
      }
      for (final text in subtitleAnchorTokens(row['word'] as String)) {
        tokens.add((
          text: text,
          at: speech.start + at,
          probability: probability,
        ));
      }
    }
    final found = <_Anchor>[];
    for (var i = 0; i + 4 <= tokens.length; i++) {
      final group = tokens.sublist(i, i + 4);
      if (group.any((t) => t.probability < .65) ||
          group.last.at < group.first.at ||
          group.last.at - group.first.at > 8) {
        continue;
      }
      final choices = prefixes[group.map((t) => t.text).join(' ')];
      if (choices == null || choices.length != 1) continue;
      final cue = choices.single;
      found.add((
        cue: cue.index,
        media: group.first.at,
        subtitle: cue.start,
        window: speech.start,
      ));
    }
    if (found.isEmpty) return;
    final shifts = found.map((p) => p.subtitle - p.media).toList()..sort();
    if (shifts.last - shifts.first > .6) {
      clear();
      return;
    }
    final before = proof;
    if (before != null &&
        found.any(
          (p) =>
              (p.subtitle - (before.rate * p.media + before.offset)).abs() > .8,
        )) {
      clear();
    }
    for (final point in found) {
      // The same cue observed in overlapping windows is one piece of evidence.
      if (!points.any((p) => p.cue == point.cue)) points.add(point);
    }
    points.sort((a, b) => a.media.compareTo(b.media));
    if (points.length > 24) points.removeRange(0, points.length - 24);
    final windows = points.map((p) => p.window).toSet().length;
    if (points.length < 2 || windows < 2) return;
    final span = points.last.media - points.first.media;
    if (span < 1) return;
    var rate = 1.0;
    final offsets = points.map((p) => p.subtitle - p.media).toList()..sort();
    var offset = offsets[offsets.length ~/ 2];
    var residual = points
        .map((p) => (p.subtitle - p.media - offset).abs())
        .reduce(math.max);
    if (points.length >= 3 && windows >= 3 && span >= 8) {
      final meanX =
          points.map((p) => p.media).reduce((a, b) => a + b) / points.length;
      final meanY =
          points.map((p) => p.subtitle).reduce((a, b) => a + b) / points.length;
      final variance = points
          .map((p) => math.pow(p.media - meanX, 2))
          .reduce((a, b) => a + b);
      final covariance = points
          .map((p) => (p.media - meanX) * (p.subtitle - meanY))
          .reduce((a, b) => a + b);
      final fitted = covariance / variance;
      final intercept = meanY - fitted * meanX;
      final error = points
          .map((p) => (p.subtitle - fitted * p.media - intercept).abs())
          .reduce(math.max);
      if (fitted >= .95 && fitted <= 1.05 && error <= .25) {
        rate = fitted;
        offset = intercept;
        residual = error;
      }
    }
    if (!rate.isFinite || !offset.isFinite || residual > .35) {
      proof = null;
      return;
    }
    proof = LocalAlignmentProof(
      resource.descriptor.id,
      resource.descriptor.version,
      rate,
      offset,
      points.length,
      windows,
      span,
      residual,
    );
  }
}

/// Playback-scoped alignment over downloaded movie coordinates. It does not
/// read a server LOCKED window and has no HTTP or upload capability.
class LocalSubtitleAlignment {
  String? _scope, _programme, _variant;
  String _language = 'en';
  int? _epoch;
  String? _asset;
  bool _ad = true;
  final _speech = <_Speech>[];
  List<_EditionClock> _editions = [];
  _EditionClock? _winner;

  LocalAlignmentProof? get proof => _winner?.proof;
  bool get locked => proof != null;
  bool get hasResources => _editions.isNotEmpty;
  int get retainedSpeechWindows => _speech.length;

  void configure(
    String scope,
    String programmeKey,
    String language,
    String? variant,
  ) {
    if (_scope == scope &&
        _programme == programmeKey &&
        _language == language &&
        _variant == variant) {
      return;
    }
    final samePlayback = _scope == scope && _programme == programmeKey;
    _scope = scope;
    _programme = programmeKey;
    _language = language;
    _variant = variant;
    _editions = [];
    _winner = null;
    _speech.clear();
    if (!samePlayback) {
      _epoch = null;
      _asset = null;
      _ad = true;
    }
  }

  void install(List<DownloadedSubtitleResource> resources) {
    if (resources.any((r) => r.programmeKey != _programme)) {
      reject();
      return;
    }
    final previous = {
      for (final e in _editions) e.resource.descriptor.version: e,
    };
    _editions = resources
        .where(
          (r) => _variant == null || r.descriptor.variantIds.contains(_variant),
        )
        .take(3)
        .map((r) => previous[r.descriptor.version] ?? _EditionClock(r))
        .toList();
    if (!_editions.contains(_winner)) _winner = null;
    for (final edition in _editions) {
      if (!previous.containsKey(edition.resource.descriptor.version)) {
        for (final speech in _speech) {
          edition.accept(speech);
        }
      }
    }
    _choose();
  }

  void setPlayback(int epoch, String asset, {required bool ad}) {
    if (_epoch == epoch && _asset == asset && _ad == ad) return;
    _epoch = epoch;
    _asset = asset;
    _ad = ad;
    clearClock();
  }

  void clearClock() {
    _speech.clear();
    _winner = null;
    for (final edition in _editions) {
      edition.clear();
    }
  }

  void reject() {
    clearClock();
    _editions = [];
  }

  void observe(
    List<dynamic> words,
    double start,
    double end, {
    required int epoch,
    required String asset,
    required String? audioLanguage,
  }) {
    if (_ad ||
        _scope == null ||
        epoch != _epoch ||
        asset != _asset ||
        !start.isFinite ||
        !end.isFinite ||
        start < 0 ||
        end <= start ||
        end - start > 40 ||
        words.length > 512) {
      return;
    }
    final speech = (
      start: start,
      end: end,
      words: List<dynamic>.unmodifiable(words),
      language: resourceLanguage(audioLanguage),
    );
    if (_speech.any((s) => s.start == start)) return;
    _speech.add(speech);
    _speech.sort((a, b) => a.start.compareTo(b.start));
    if (_speech.length > 8) _speech.removeRange(0, _speech.length - 8);
    for (final edition in _editions) {
      edition.accept(speech);
    }
    _choose();
  }

  void _choose() {
    if (_winner?.proof != null) return;
    _winner = _editions.where((e) => e.proof != null).firstOrNull;
  }

  String textAt(double position) {
    final winner = _winner, clock = proof;
    if (_ad || winner == null || clock == null || !position.isFinite) return '';
    final available = winner.resource.tracks
        .where(
          (track) =>
              !track.reference || subtitleLanguage(track.language) != null,
        )
        .toList();
    final track = _variant == null
        ? selectSubtitle(
            available,
            _language,
            language: (t) => t.language,
            usable: (t) => t.cues.isNotEmpty,
          )
        : available.where((t) => t.variantId == _variant).firstOrNull;
    if (track == null) return '';
    final at = clock.rate * position + clock.offset;
    return track.cues
        .where((cue) => cue.start <= at && at < cue.end)
        .map((cue) => cue.text)
        .join('\n');
  }
}
