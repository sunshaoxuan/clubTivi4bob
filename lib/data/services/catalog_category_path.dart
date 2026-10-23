/// Canonical paths are supplied by the shared catalog and remain valid offline.
class CatalogCategoryPath {
  static const roots = {'中国', '国际', '其他', '广播', '数字', '网络直播', '轮播', '点播'};

  static bool valid(String? value) {
    if (value == null || value.length > 192) return false;
    final parts = value.split(' / ');
    return parts.length <= 8 &&
        roots.contains(parts.first) &&
        parts.every(
          (p) =>
              p.isNotEmpty &&
              p.length <= 64 &&
              p.trim() == p &&
              !RegExp(r'[\x00-\x1f/\\]').hasMatch(p),
        );
  }

  /// Automatic alternatives cannot cross different live rooms or loop feeds.
  static String contentScope(String? group, String url) {
    final uri = Uri.tryParse(url);
    final host = uri?.host.toLowerCase() ?? '';
    final path = uri?.path.toLowerCase() ?? '';
    final text = group ?? '';
    if (text.contains('轮播') || text.contains('輪播')) return 'loop:$url';
    if (RegExp(r'\.(mp4|mkv|avi|mov|webm)$').hasMatch(path))
      return 'video:$url';
    if (text.split(' / ').contains('网络直播') ||
        host == 'cdn.ttvb.eu.org' ||
        [
          '.huya.com',
          '.douyu.com',
          '.douyucdn.cn',
          '.bilivideo.com',
          '.acgvideo.com',
          '.kwimgs.com',
        ].any(host.endsWith)) {
      return 'live:${uri?.replace(fragment: '') ?? url}';
    }
    final parts = text.split(' / ');
    final country = valid(text) && parts.first == '国际' && parts.length > 1
        ? parts[1]
        : valid(text) && parts.first == '中国' ? '中国' : '';
    return 'television:$country';
  }
}
