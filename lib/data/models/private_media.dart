import 'show.dart';

enum MediaKind { movie, series }

String normalizeMediaTitle(String title) => title
    .toLowerCase()
    .replaceAll(RegExp(r'\s*[\[(](?:19|20)\d\d[\])]\s*$'), '')
    .replaceAll(RegExp(r'[^\p{L}\p{N}]+', unicode: true), ' ')
    .trim();

/// Metadata only. The stream is resolved locally after a user selects a source.
class PrivateMedia {
  final String providerId, title, category, extension;
  final int sourceId;
  final MediaKind kind;
  final int? tmdbId, year;
  const PrivateMedia({
    required this.providerId,
    required this.sourceId,
    required this.kind,
    required this.title,
    required this.category,
    required this.extension,
    this.year,
    this.tmdbId,
  });

  int matchScore(Show show) {
    if ((kind == MediaKind.movie) != (show.type == ShowType.movie)) return 0;
    if (tmdbId != null && (show.tmdbId ?? 0) > 0) {
      return tmdbId == show.tmdbId ? 100 : 0;
    }
    final key = normalizeMediaTitle(title);
    if (key.isEmpty || key != normalizeMediaTitle(show.title)) return 0;
    if (year != null && show.year != null) return year == show.year ? 80 : 0;
    return 60;
  }
}

class PrivateEpisode {
  final int season, number, id;
  final String title, extension;
  const PrivateEpisode(
    this.season,
    this.number,
    this.id,
    this.title,
    this.extension,
  );
}
