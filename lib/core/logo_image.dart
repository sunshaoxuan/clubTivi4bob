import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/painting.dart';
import 'package:path/path.dart' as p;

/// Channel logos on this device. A logo that was loaded once is read from here
/// afterwards, also in later sessions and without a connection.
class LogoStore {
  LogoStore(
    this.directory, {
    DateTime Function()? now,
    this.maxBytes = 128 << 20,
  }) : _now = now ?? DateTime.now;

  /// Unset until the app has found its cache folder, and in widget tests; logos
  /// then come from the network and stay in memory only.
  static LogoStore? instance;

  static const maxLogoBytes = 8 << 20;

  /// An older logo is still shown at once and replaced in the background.
  static const maxAge = Duration(days: 30);

  final Directory directory;
  final int maxBytes;
  final DateTime Function() _now;

  File _file(String url) =>
      File(p.join(directory.path, sha256.convert(utf8.encode(url)).toString()));

  Future<({Uint8List bytes, bool expired})?> read(String url) async {
    try {
      final file = _file(url);
      final stat = await file.stat();
      if (stat.type != FileSystemEntityType.file || stat.size == 0) return null;
      return (
        bytes: await file.readAsBytes(),
        expired: _now().difference(stat.modified) > maxAge,
      );
    } on FileSystemException {
      return null;
    }
  }

  Future<void> write(String url, Uint8List bytes) async {
    try {
      await directory.create(recursive: true);
      final file = _file(url);
      final part = File('${file.path}.${identityHashCode(bytes)}.part');
      await part.writeAsBytes(bytes);
      await part.rename(file.path);
      await file.setLastModified(_now());
    } on FileSystemException {
      // A full or read-only disk costs only the next download.
    }
  }

  Future<void> remove(String url) async {
    try {
      await _file(url).delete();
    } on FileSystemException {
      // Already gone.
    }
  }

  /// Drops the oldest logos once the folder has outgrown its size, and what an
  /// interrupted write left behind.
  Future<void> prune() async {
    try {
      if (!await directory.exists()) return;
      final files = <({File file, FileStat stat})>[];
      var total = 0;
      await for (final entry in directory.list(followLinks: false)) {
        if (entry is! File) continue;
        if (entry.path.endsWith('.part')) {
          await entry.delete();
          continue;
        }
        final stat = await entry.stat();
        total += stat.size;
        files.add((file: entry, stat: stat));
      }
      if (total <= maxBytes) return;
      files.sort((a, b) => a.stat.modified.compareTo(b.stat.modified));
      for (final item in files) {
        if (total <= maxBytes * 3 ~/ 4) break;
        await item.file.delete();
        total -= item.stat.size;
      }
    } on FileSystemException {
      // Tried again at the next start.
    }
  }
}

/// A network image that is kept in [LogoStore].
@immutable
class LogoImage extends ImageProvider<LogoImage> {
  const LogoImage(this.url);
  final String url;

  static final _refreshing = <String>{};
  static HttpClient? _client;

  @override
  Future<LogoImage> obtainKey(ImageConfiguration configuration) =>
      SynchronousFuture<LogoImage>(this);

  @override
  ImageStreamCompleter loadImage(LogoImage key, ImageDecoderCallback decode) =>
      MultiFrameImageStreamCompleter(
        codec: _load(decode),
        scale: 1,
        debugLabel: url,
      );

  Future<ui.Codec> _load(ImageDecoderCallback decode) async {
    try {
      final store = LogoStore.instance;
      final stored = await store?.read(url);
      if (stored != null) {
        try {
          final codec = await _decode(stored.bytes, decode);
          if (stored.expired) unawaited(_refresh(store!));
          return codec;
        } catch (_) {
          await store!.remove(url);
        }
      }
      final bytes = await _download();
      final codec = await _decode(bytes, decode);
      // Only what really is an image is kept.
      if (store != null) unawaited(store.write(url, bytes));
      return codec;
    } catch (_) {
      // A failed logo may be tried again when it is next shown.
      scheduleMicrotask(() => PaintingBinding.instance.imageCache.evict(this));
      rethrow;
    }
  }

  static Future<ui.Codec> _decode(
    Uint8List bytes,
    ImageDecoderCallback decode,
  ) async => decode(await ui.ImmutableBuffer.fromUint8List(bytes));

  Future<void> _refresh(LogoStore store) async {
    if (!_refreshing.add(url)) return;
    try {
      final bytes = await _download();
      final codec = await _decode(
        bytes,
        (buffer, {getTargetSize}) => ui.instantiateImageCodecWithSize(
          buffer,
          getTargetSize: getTargetSize,
        ),
      );
      codec.dispose();
      await store.write(url, bytes);
    } catch (_) {
      // The stored logo stays in use.
    } finally {
      _refreshing.remove(url);
    }
  }

  Future<Uint8List> _download() async {
    final uri = Uri.base.resolve(url);
    // The app's network guard is installed globally and applies here too.
    final client =
        debugNetworkImageHttpClientProvider?.call() ??
        (_client ??= HttpClient()..autoUncompress = false);
    final request = await client.getUrl(uri);
    final response = await request.close();
    if (response.statusCode != HttpStatus.ok) {
      await response.drain<void>();
      throw NetworkImageLoadException(
        statusCode: response.statusCode,
        uri: uri,
      );
    }
    final bytes = await consolidateHttpClientResponseBytes(response);
    if (bytes.isEmpty || bytes.length > LogoStore.maxLogoBytes) {
      throw HttpException('Unusable logo', uri: uri);
    }
    return bytes;
  }

  @override
  bool operator ==(Object other) => other is LogoImage && other.url == url;

  @override
  int get hashCode => url.hashCode;

  @override
  String toString() => 'LogoImage("$url")';
}
