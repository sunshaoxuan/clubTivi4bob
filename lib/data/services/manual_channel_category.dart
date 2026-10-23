import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

import 'channel_category_classifier.dart';
import 'catalog_category_path.dart';

class ChannelCategoryDestination {
  ChannelCategoryDestination(List<String> path)
    : path = List.unmodifiable(path);
  final List<String> path;

  static List<String> get countries => [
    '中国',
    ...(ChannelCategoryClassifier.internationalCountryNames.values
        .toSet()
        .toList()
      ..sort()),
    '未识别地区',
  ];

  static List<String> children(
    List<String> path, {
    Iterable<String> groups = const [],
  }) {
    final result = <String>{..._defaultChildren(path)};
    for (final group in groups.where(CatalogCategoryPath.valid)) {
      var candidate = group.split(' / ');
      if (candidate.first == '国际' &&
          candidate.length > 1 &&
          countries.contains(candidate[1])) {
        candidate = candidate.skip(1).toList();
      }
      if (candidate.length > path.length &&
          List.generate(
            path.length,
            (i) => candidate[i] == path[i],
          ).every((v) => v)) {
        result.add(candidate[path.length]);
      }
    }
    return result.toList();
  }

  static List<String> _defaultChildren(List<String> path) {
    if (path.isEmpty) return countries;
    if (path.length == 1) {
      if (path.first == '国际') return [];
      return path.first == '中国'
          ? ['央视', '地方', '数字', '广播', '其他']
          : ChannelCategoryClassifier.internationalGenres;
    }
    if (path.length == 2 && path.first == '中国' && path[1] == '地方') {
      return ChannelCategoryClassifier.provinceCategories;
    }
    return [];
  }

  bool get valid {
    if (path.isEmpty) return false;
    if (path.first == '国际' && path.length < 2) return false;
    if (!CatalogCategoryPath.roots.contains(path.first) &&
        !countries.contains(path.first))
      return false;
    if (path.first == '中国' &&
        (path.length < 2 || path[1] == '地方' && path.length != 3))
      return false;
    if (path.length == 3 &&
        path.first == '中国' &&
        path[1] == '地方' &&
        !ChannelCategoryClassifier.provinceCategories.contains(path[2]))
      return false;
    return CatalogCategoryPath.valid(group);
  }

  String get category => ChannelCategoryClassifier.publishedCategory(group);
  String get country =>
      path.first == '国际' && path.length > 1 ? path[1] : path.first;
  String get group {
    if (path.isEmpty) return '';
    if (path.length == 3 && path.first == '中国' && path[1] == '地方')
      return '中国 / ${path.last}';
    return CatalogCategoryPath.roots.contains(path.first)
        ? path.join(' / ')
        : '国际 / ${path.join(' / ')}';
  }
}

/// Route URLs survive provider refreshes and website channel-ID replacements.
/// Every known alternative of the selected channel receives the same choice.
class ManualChannelCategory {
  static const preferenceKey = 'bobtv_manual_route_categories_v1';

  static Future<Map<String, ChannelCategoryDestination>> load() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final decoded = jsonDecode(prefs.getString(preferenceKey) ?? '{}');
      if (decoded is! Map) return {};
      final result = <String, ChannelCategoryDestination>{};
      for (final entry in decoded.entries) {
        if (entry.key is! String ||
            entry.key.isEmpty ||
            entry.value is! List ||
            !(entry.value as List).every((value) => value is String)) {
          continue;
        }
        final destination = ChannelCategoryDestination(
          (entry.value as List).cast<String>(),
        );
        if (destination.valid) result[entry.key as String] = destination;
      }
      return result;
    } catch (_) {
      return {};
    }
  }

  static Future<void> save(
    Iterable<String> urls,
    ChannelCategoryDestination destination,
  ) async {
    if (!destination.valid) throw ArgumentError('Invalid channel category');
    final current = await load();
    for (final url in urls.where((url) => url.isNotEmpty)) {
      current[url] = destination;
    }
    final prefs = await SharedPreferences.getInstance();
    if (!await prefs.setString(
      preferenceKey,
      jsonEncode({
        for (final entry in current.entries) entry.key: entry.value.path,
      }),
    )) {
      throw StateError('Could not save channel category');
    }
  }

  static Future<void> remove(Iterable<String> urls) async {
    final current = await load();
    for (final url in urls) {
      current.remove(url);
    }
    final prefs = await SharedPreferences.getInstance();
    if (!await prefs.setString(
      preferenceKey,
      jsonEncode({for (final e in current.entries) e.key: e.value.path}),
    )) {
      throw StateError('Could not reconcile channel categories');
    }
  }
}
