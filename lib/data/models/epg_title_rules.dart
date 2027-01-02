import 'epg.dart';

part 'epg_title_rules.g.dart';

final _spaces = RegExp(r'\s+');

/// Keep indices so programme metadata can be removed in the same operation.
Set<int> rejectedEpgRows(List<EpgProgramme> rows) => rejectedTitleIndices(
  rows,
  title: (p) => p.title,
  channel: (p) => (p.sourceId, p.channelId),
);

/// Omit channel only for a response containing a single stream.
Set<int> rejectedTitleIndices<T>(
  List<T> rows, {
  required String Function(T) title,
  (String, String) Function(T)? channel,
}) {
  final groups = <(String, String, String, RegExp), (Set<String>, List<int>)>{};
  final rejected = <int>{};
  for (var i = 0; i < rows.length; i++) {
    final row = rows[i];
    final text = title(row).trim().toLowerCase().replaceAll(_spaces, ' ');
    final split = text.lastIndexOf(' - ');
    for (final (pattern, minimum) in _rules) {
      if (minimum == 1) {
        if (!pattern.hasMatch(text)) continue;
        rejected.add(i);
      } else {
        if (split <= 0) continue;
        final suffix = text.substring(split + 3);
        if (!pattern.hasMatch(suffix)) continue;
        final (sourceId, channelId) = channel?.call(row) ?? ('', '');
        final key = (sourceId, channelId, text.substring(0, split), pattern);
        final (distinct, indices) = groups[key] ??= (<String>{}, <int>[]);
        distinct.add(suffix);
        indices.add(i);
        if (distinct.length >= minimum) {
          rejected.addAll(indices);
          indices.clear();
        }
      }
      break;
    }
  }
  return rejected;
}

void removeEpgRows<T>(List<T> rows, Set<int> rejected) {
  if (rejected.isEmpty) return;
  var index = 0;
  rows.removeWhere((_) => rejected.contains(index++));
}
