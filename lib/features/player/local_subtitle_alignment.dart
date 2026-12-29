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
        (rune >= 0x0400 && rune <= 0x052f) ||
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
    for (final track in resource.tracks.where((t) => !t.generated)) {
      final index = <String, List<LocalSubtitleCue>>{};
      for (final cue in track.cues) {
        final words = subtitleAnchorTokens(cue.text);
        if (words.length < 4) continue;
        index.putIfAbsent(words.take(4).join(' '), () => []).add(cue);
      }
      prefixes[track.language] = index;
    }
  }
  final DownloadedSubtitleResource resource;
  final prefixes = <String, Map<String, List<LocalSubtitleCue>>>{};
  final points = <_Anchor>[];
  LocalAlignmentProof? proof;

  void clear() {
    points.clear();
    proof = null;
  }

  void accept(_Speech speech) {
    final acoustic = prefixes[speech.language];
    if (acoustic == null) return;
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
      final choices = acoustic[group.map((t) => t.text).join(' ')];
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
    final fresh = <_Anchor>[];
    for (final point in found) {
      // Overlap repetitions never create independent evidence.
      if (!points.any((p) => p.cue == point.cue)) {
        points.add(point);
        fresh.add(point);
      }
    }
    if (fresh.isEmpty) return;
    points.sort((a, b) => a.media.compareTo(b.media));
    if (points.length > 24) points.removeRange(0, points.length - 24);
    final proposals = <LocalAlignmentProof>[];
    void propose(double rate, double offset) {
      if (!rate.isFinite || rate < .95 || rate > 1.05) return;
      var group = points
          .where((p) => (p.subtitle - rate * p.media - offset).abs() <= .35)
          .toList();
      // Distinct, unique cue onsets can agree inside one sample. Sparse
      // dialogue need not produce a fixed number or cadence of windows.
      if (group.length < 2) return;
      var span = group.last.media - group.first.media;
      if (span < 1) return;
      // Excluding any inconsistent onset requires stronger support. A fitted
      // playback rate requires three independent windows and a measured span.
      if (group.length < points.length && group.length < 3) return;
      final fitRate =
          group.length >= 3 &&
          group.map((p) => p.window).toSet().length >= 3 &&
          span >= 8;
      if (rate != 1 && !fitRate) return;
      if (fitRate) {
        final meanX =
            group.map((p) => p.media).reduce((a, b) => a + b) / group.length;
        final meanY =
            group.map((p) => p.subtitle).reduce((a, b) => a + b) / group.length;
        final variance = group
            .map((p) => math.pow(p.media - meanX, 2))
            .reduce((a, b) => a + b);
        rate =
            group
                .map((p) => (p.media - meanX) * (p.subtitle - meanY))
                .reduce((a, b) => a + b) /
            variance;
        offset = meanY - rate * meanX;
      } else {
        final offsets = group.map((p) => p.subtitle - p.media).toList()..sort();
        offset = offsets[offsets.length ~/ 2];
      }
      if (!rate.isFinite || !offset.isFinite || rate < .95 || rate > 1.05) {
        return;
      }
      final error = group
          .map((p) => (p.subtitle - rate * p.media - offset).abs())
          .reduce(math.max);
      if (error > (fitRate ? .25 : .35)) return;
      // A timing cluster also has to preserve dialogue order.
      for (var i = 1; i < group.length; i++) {
        if (group[i].subtitle <= group[i - 1].subtitle) return;
      }
      proposals.add(
        LocalAlignmentProof(
          resource.descriptor.id,
          resource.descriptor.version,
          rate,
          offset,
          group.length,
          group.map((p) => p.window).toSet().length,
          span,
          error,
        ),
      );
    }

    for (var i = 0; i < points.length; i++) {
      final a = points[i];
      propose(1, a.subtitle - a.media);
      for (var j = i + 1; j < points.length; j++) {
        final b = points[j], distance = b.media - a.media;
        if (distance < 8) continue;
        final rate = (b.subtitle - a.subtitle) / distance;
        propose(rate, a.subtitle - rate * a.media);
      }
    }
    final previous = proof;
    proof = null;
    if (proposals.isEmpty) {
      // An imprecise onset alone cannot invalidate an established clock.
      // Explicit timing contradictions must still suspend captions.
      if (previous != null &&
          fresh.every(
            (p) =>
                (p.subtitle - previous.rate * p.media - previous.offset)
                    .abs() <=
                .8,
          )) {
        proof = previous;
      }
      return;
    }
    proposals.sort((a, b) {
      final support = b.anchors.compareTo(a.anchors);
      return support != 0 ? support : a.residual.compareTo(b.residual);
    });
    final best = proposals.first;
    final edges = [points.first.media, points.last.media];
    if (proposals.any(
      (other) =>
          other.anchors >= best.anchors &&
          edges.any(
            (at) =>
                ((best.rate - other.rate) * at + best.offset - other.offset)
                    .abs() >
                .8,
          ),
    )) {
      return;
    }
    // A new, confidently matched conflicting scene suspends display. Retain
    // bounded numeric hypotheses so one imprecise onset cannot poison all
    // subsequent independent evidence, or silently erase a competing clock.
    if (fresh.any(
      (p) => (p.subtitle - best.rate * p.media - best.offset).abs() > .8,
    )) {
      return;
    }
    if (previous != null &&
        previous.rate == 1 &&
        best.rate == 1 &&
        fresh.every(
          (p) => (p.subtitle - p.media - previous.offset).abs() <= .35,
        )) {
      // Once located, a new unique cue can gently correct the existing clock.
      // Silence, unmatched words and overlap repetitions never reach this
      // branch and therefore cannot erase or repeatedly nudge a valid offset.
      final corrections =
          fresh.map((p) => p.subtitle - p.media - previous.offset).toList()
            ..sort();
      final offset = previous.offset + corrections[corrections.length ~/ 2] / 4;
      final support = points.where(
        (p) => (p.subtitle - best.rate * p.media - best.offset).abs() <= .35,
      );
      final residual = support
          .map((p) => (p.subtitle - p.media - offset).abs())
          .reduce(math.max);
      if (residual <= .35) {
        proof = LocalAlignmentProof(
          best.resourceId,
          best.version,
          1,
          offset,
          best.anchors,
          best.windows,
          best.span,
          residual,
        );
        return;
      }
    }
    proof = best;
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
    // Growing PCM windows reuse the same origin. Only discard a replay
    // without new audio. Edition clocks deduplicate by cue, not by decode.
    if (_speech.any((s) => s.start == start && s.end >= end)) return;
    _speech.add(speech);
    _speech.sort((a, b) => a.start.compareTo(b.start));
    if (_speech.length > 8) _speech.removeRange(0, _speech.length - 8);
    for (final edition in _editions) {
      edition.accept(speech);
    }
    _choose();
  }

  void _choose() {
    final proven = _editions.where((e) => e.proof != null).toList();
    // A language preference never lends one edition's clock to another cut.
    // Rank only independently proven editions, retaining a current winner
    // when its usable language has the same priority.
    final current = _winner;
    final ordered = [
      if (current != null && proven.contains(current)) current,
      ...proven.where((e) => !identical(e, current)),
    ];
    _winner = _variant == null
        ? selectSubtitle(
                ordered,
                _language,
                language: (e) => _displayTrackFor(e)?.language,
              ) ??
              ordered.firstOrNull
        : ordered.where((e) => _displayTrackFor(e) != null).firstOrNull;
  }

  LocalSubtitleTrack? _displayTrackFor(_EditionClock edition) {
    final available = edition.resource.tracks
        .where(
          (track) =>
              !track.reference || subtitleLanguage(track.language) != null,
        )
        .toList();
    return _variant == null
        ? selectSubtitle(
            available,
            _language,
            language: (t) => t.language,
            usable: (t) => t.cues.isNotEmpty,
          )
        : available.where((t) => t.variantId == _variant).firstOrNull;
  }

  LocalSubtitleTrack? get _displayTrack =>
      _winner == null ? null : _displayTrackFor(_winner!);

  String? get displayLanguage => _displayTrack?.language;

  String textAt(double position) {
    final clock = proof, track = _displayTrack;
    if (_ad || clock == null || !position.isFinite) return '';
    if (track == null) return '';
    final at = clock.rate * position + clock.offset;
    return track.cues
        .where((cue) => cue.start <= at && at < cue.end)
        .map((cue) => cue.text)
        .join('\n');
  }
}
