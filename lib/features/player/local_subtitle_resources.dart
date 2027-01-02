import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:html/parser.dart' as html;
import '../../core/server_egress.dart';
import 'package:path_provider/path_provider.dart';

final _resourceHash = RegExp(r'^[a-f0-9]{64}$');
const maxSubtitleResourceBytes = 2 * 1024 * 1024;
const _sourceLanguages = {
  'en',
  'zh-CN',
  'zh-TW',
  'ja',
  'fr',
  'es',
  'ko',
  'de',
  'it',
  'pt',
  'ru',
  'nl',
  'pl',
  'sv',
  'tr',
};
bool _keys(Map value, Set<String> keys) =>
    value.length == keys.length && value.keys.every(keys.contains);

String? resourceLanguage(String? value) {
  if (value == null) return null;
  if (_sourceLanguages.contains(value)) return value;
  final base = value.toLowerCase().split(RegExp('[-_]')).first;
  return _sourceLanguages.contains(base) ? base : null;
}

// Preserve the native recognizer's script-normalized Chinese language, while
// retaining source-only languages that are not selectable display languages.
String? resourceRecognitionLanguage(String? detected, String? normalized) =>
    resourceLanguage(normalized) ?? resourceLanguage(detected);

/// HTTP status without the provider URL or response body.
class SubtitleDownloadStatus implements Exception {
  const SubtitleDownloadStatus(this.code, [this.retryAfter]);
  final int code;
  final String? retryAfter;
}

/// The initiating playback scope ended; another current scope may fetch afresh.
class SubtitleResourceFetchCancelled implements Exception {
  const SubtitleResourceFetchCancelled();
}

class SubtitleResourceDescriptor {
  const SubtitleResourceDescriptor({
    required this.id,
    required this.version,
    required this.referenceVersion,
    required this.sourceLanguage,
    required this.bytes,
    required this.variantIds,
    this.original,
    this.display,
  });
  final String id, version, referenceVersion, sourceLanguage;
  final int bytes;
  final SubtitleResourceDescriptor? display;
  final ({String fileId, String imdbId, int cueCount})? original;
  static Uri? _originalUri(String fileId, String language) {
    if (RegExp(r'^[1-9][0-9]{0,14}$').hasMatch(fileId)) {
      return Uri.https(
        'subs5.strem.io',
        '/en/download/subencoding-stremio-utf8/src-api/file/$fileId',
      );
    }
    if (!_sourceLanguages.contains(language) ||
        !RegExp(
          r'^cat:[1-9][0-9]{0,7}/[A-Za-z0-9][A-Za-z0-9._()\[\]-]{0,199}-' +
              RegExp.escape(language) +
              r'\.srt$',
        ).hasMatch(fileId)) {
      return null;
    }
    return Uri.https('www.subtitlecat.com', '/subs/${fileId.substring(4)}');
  }

  Future<Uint8List> downloadOriginal() async {
    final file = original;
    final uri = file == null ? null : _originalUri(file.fileId, sourceLanguage);
    if (uri == null) {
      throw const FormatException('Invalid original subtitle ID');
    }
    final client = ServerEgress.createMediaClient();
    client.connectionTimeout = const Duration(seconds: 5);
    try {
      final request = await client.getUrl(uri);
      request.followRedirects = false;
      final response = await request.close().timeout(
        const Duration(seconds: 8),
      );
      if (response.statusCode != 200) {
        throw SubtitleDownloadStatus(
          response.statusCode,
          response.headers.value('retry-after'),
        );
      }
      if (response.contentLength > maxSubtitleResourceBytes) {
        throw const FormatException('Oversized subtitle');
      }
      final data = BytesBuilder(copy: false);
      await for (final chunk in response.timeout(const Duration(seconds: 8))) {
        if (data.length + chunk.length > maxSubtitleResourceBytes) {
          throw const FormatException('Oversized subtitle');
        }
        data.add(chunk);
      }
      return data.takeBytes();
    } finally {
      client.close(force: true);
    }
  }

  final List<String> variantIds;

  static SubtitleResourceDescriptor parse(Map value) {
    final id = value['id'],
        version = value['version'],
        reference = value['referenceVersion'];
    final language = value['sourceLanguage'];
    final direct = value['originalSrt'];
    final bytes = direct == null ? value['bytes'] : maxSubtitleResourceBytes;
    if (direct != null &&
        (direct is! Map ||
            !_keys(direct, {'imdbId', 'fileId', 'cueCount'}) ||
            direct['fileId'] is! String ||
            language is! String ||
            _originalUri(direct['fileId'], language) == null ||
            direct['imdbId'] is! String ||
            !RegExp(r'^tt[0-9]{7,10}$').hasMatch(direct['imdbId']) ||
            direct['cueCount'] is! int ||
            direct['cueCount'] < 3 ||
            direct['cueCount'] > 20000)) {
      throw const FormatException('Invalid original subtitle');
    }
    final variants = value['variantIds'];
    SubtitleResourceDescriptor? display;
    final extra = value['displaySrt'];
    if (extra != null) {
      if (extra is! Map ||
          extra.containsKey('displaySrt') ||
          direct == null ||
          language != 'en' ||
          variants is! List ||
          variants.length != 2) {
        throw const FormatException('Invalid display attachment');
      }
      display = parse(extra);
      if (display.original == null ||
          display.original!.imdbId != direct['imdbId'] ||
          display.original!.fileId == direct['fileId'] ||
          display.version == version ||
          display.variantIds.length != 1 ||
          display.variantIds.single != variants.last ||
          variants.first == variants.last ||
          display.id == id ||
          !const {
            'zh-CN',
            'zh-TW',
            'ja',
            'es',
            'fr',
            'ko',
          }.contains(display.sourceLanguage)) {
        throw const FormatException('Display attachment scope mismatch');
      }
    }
    if (value['identityVerified'] != true ||
        value['deliveryAllowed'] != (direct == null) ||
        (direct != null &&
            variants is List &&
            variants.length > (display == null ? 1 : 2)) ||
        id is! String ||
        !_resourceHash.hasMatch(id) ||
        version is! String ||
        !_resourceHash.hasMatch(version) ||
        reference is! String ||
        !_resourceHash.hasMatch(reference) ||
        language is! String ||
        !_sourceLanguages.contains(language) ||
        bytes is! int ||
        bytes <= 0 ||
        bytes > maxSubtitleResourceBytes ||
        variants is! List ||
        variants.length > 3 ||
        variants.any((v) => v is! String || !_resourceHash.hasMatch(v))) {
      throw const FormatException('Unapproved subtitle resource');
    }
    return SubtitleResourceDescriptor(
      id: id,
      display: display,
      version: version,
      referenceVersion: reference,
      sourceLanguage: language,
      bytes: bytes,
      original: direct == null
          ? null
          : (
              fileId: direct['fileId'] as String,
              imdbId: direct['imdbId'] as String,
              cueCount: direct['cueCount'] as int,
            ),
      variantIds: List<String>.unmodifiable(variants.cast<String>()),
    );
  }
}

class LocalSubtitleCue {
  const LocalSubtitleCue(this.index, this.start, this.end, this.text);
  final int index;
  final double start, end;
  final String text;
}

class LocalSubtitleTrack {
  const LocalSubtitleTrack(
    this.language,
    this.variantId,
    this.version,
    this.reference,
    this.generated,
    this.cues,
  );
  final String language, version;
  final String? variantId;
  final bool reference, generated;
  final List<LocalSubtitleCue> cues;
}

class DownloadedSubtitleResource {
  const DownloadedSubtitleResource(
    this.descriptor,
    this.programmeKey,
    this.imdbId,
    this.tracks,
  );
  final SubtitleResourceDescriptor descriptor;
  final String programmeKey, imdbId;
  final List<LocalSubtitleTrack> tracks;
  LocalSubtitleTrack get reference =>
      tracks.singleWhere((track) => track.reference);

  DownloadedSubtitleResource? retainFor(SubtitleResourceDescriptor next) {
    bool sameFile(SubtitleResourceDescriptor a, SubtitleResourceDescriptor b) =>
        a.id == b.id &&
        a.version == b.version &&
        a.sourceLanguage == b.sourceLanguage &&
        a.referenceVersion == b.referenceVersion &&
        a.original == b.original &&
        a.variantIds.firstOrNull == b.variantIds.firstOrNull;
    if (!sameFile(descriptor, next)) return null;
    if (next.original == null) return this;
    final old = descriptor.display, display = next.display;
    final keepDisplay =
        old != null && display != null && sameFile(old, display);
    return DownloadedSubtitleResource(
      next,
      programmeKey,
      imdbId,
      keepDisplay ? tracks : [reference],
    );
  }

  DownloadedSubtitleResource withDisplay(DownloadedSubtitleResource other) {
    final expected = descriptor.display;
    if (expected == null ||
        other.programmeKey != programmeKey ||
        other.imdbId != imdbId ||
        other.descriptor.version != expected.version ||
        other.descriptor.id != expected.id ||
        other.descriptor.original != expected.original ||
        other.reference.language != expected.sourceLanguage ||
        other.reference.version != expected.referenceVersion ||
        other.reference.variantId != expected.variantIds.single) {
      throw const FormatException('Unbound display track');
    }
    final t = other.reference;
    return DownloadedSubtitleResource(descriptor, programmeKey, imdbId, [
      reference,
      LocalSubtitleTrack(
        t.language,
        t.variantId,
        t.version,
        false,
        false,
        t.cues,
      ),
    ]);
  }

  static Map<String, dynamic> _originalData(
    String raw,
    SubtitleResourceDescriptor descriptor,
    String key,
  ) {
    final file = descriptor.original!;
    final pattern = RegExp(
      r'^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})[^\n]*\n',
      multiLine: true,
    );
    final cues = <Map<String, Object>>[];
    final tags = RegExp(r'<[^>\n]{1,256}>');
    for (final part
        in raw.replaceAll('\r\n', '\n').split(RegExp(r'\n[ \t]*\n'))) {
      final m = pattern.firstMatch(part);
      if (m == null) continue;
      double seconds(int i) =>
          int.parse(m[i]!) * 3600 +
          int.parse(m[i + 1]!) * 60 +
          int.parse(m[i + 2]!) +
          int.parse(m[i + 3]!) / 1000;
      // Mirror parse_srt: strip tags, decode HTML entities once, then trim.
      // Escape literal angle brackets so the parser sees only text.
      final plain = part.substring(m.end).replaceAll(tags, '');
      final text =
          (plain.contains('&')
                  ? html.parseFragment(plain.replaceAll('<', '&lt;')).text!
                  : plain)
              .trim();
      if (cues.length >= file.cueCount ||
          RegExp(r'[\x00-\x08\x0B-\x1F]').hasMatch(text)) {
        throw const FormatException('Invalid original cue');
      }
      cues.add({
        'index': cues.length + 1,
        'start': seconds(1),
        'end': seconds(5),
        'text': text,
      });
    }
    if (cues.length != file.cueCount) {
      throw const FormatException('Original cue count mismatch');
    }
    return {
      'schemaVersion': 1,
      'programmeKey': key,
      'imdbId': file.imdbId,
      'id': descriptor.id,
      'sourceLanguage': descriptor.sourceLanguage,
      'referenceVersion': descriptor.referenceVersion,
      'tracks': [
        {
          'language': descriptor.sourceLanguage,
          'variantId': descriptor.variantIds.firstOrNull,
          'version': descriptor.referenceVersion,
          'alignmentReference': true,
          'generated': false,
          'cues': cues,
        },
      ],
    };
  }

  factory DownloadedSubtitleResource.decode(
    Uint8List raw,
    SubtitleResourceDescriptor descriptor,
    String programmeKey,
  ) {
    if ((descriptor.original == null && raw.length != descriptor.bytes) ||
        raw.length > maxSubtitleResourceBytes ||
        sha256.convert(raw).toString() != descriptor.version) {
      throw const FormatException('Subtitle resource digest mismatch');
    }
    final file = descriptor.original;
    final data = file == null
        ? jsonDecode(utf8.decode(raw))
        : _originalData(utf8.decode(raw), descriptor, programmeKey);

    if (data is! Map ||
        !_keys(data, {
          'schemaVersion',
          'programmeKey',
          'imdbId',
          'id',
          'sourceLanguage',
          'referenceVersion',
          'tracks',
        }) ||
        data['schemaVersion'] != 1 ||
        data['programmeKey'] != programmeKey ||
        data['id'] != descriptor.id ||
        data['sourceLanguage'] != descriptor.sourceLanguage ||
        data['referenceVersion'] != descriptor.referenceVersion ||
        data['imdbId'] is! String ||
        !RegExp(r'^tt[0-9]{7,10}$').hasMatch(data['imdbId'] as String) ||
        data['tracks'] is! List ||
        (data['tracks'] as List).isEmpty ||
        (data['tracks'] as List).length > 3) {
      throw const FormatException('Subtitle resource scope mismatch');
    }
    final tracks = <LocalSubtitleTrack>[];
    final trackKinds = <String>{};
    final variantIds = <String>{};
    for (final track in data['tracks'] as List) {
      if (track is! Map ||
          !_keys(track, {
            'language',
            'variantId',
            'version',
            'alignmentReference',
            'generated',
            'cues',
          }) ||
          track['language'] is! String ||
          !_sourceLanguages.contains(track['language']) ||
          !trackKinds.add('${track['language']}:${track['generated']}') ||
          track['version'] is! String ||
          !_resourceHash.hasMatch(track['version'] as String) ||
          track['alignmentReference'] is! bool ||
          track['generated'] is! bool ||
          (track['variantId'] != null &&
              (!descriptor.variantIds.contains(track['variantId']) ||
                  !variantIds.add(track['variantId'] as String))) ||
          track['cues'] is! List ||
          (track['cues'] as List).length < 3 ||
          (track['cues'] as List).length > 20000) {
        throw const FormatException('Invalid subtitle resource track');
      }
      final cues = <LocalSubtitleCue>[];
      final indexes = <int>{};
      var previous = -1.0;
      for (final cue in track['cues'] as List) {
        if (cue is! Map ||
            !_keys(cue, {'index', 'start', 'end', 'text'}) ||
            cue['index'] is! int ||
            (cue['index'] as int) < 0 ||
            !indexes.add(cue['index'] as int) ||
            cue['start'] is! num ||
            cue['end'] is! num ||
            cue['text'] is! String ||
            (cue['text'] as String).isEmpty ||
            (cue['text'] as String).length > 8192) {
          throw const FormatException('Invalid subtitle resource cue');
        }
        final start = (cue['start'] as num).toDouble(),
            end = (cue['end'] as num).toDouble();
        if (!start.isFinite ||
            !end.isFinite ||
            start < 0 ||
            start < previous ||
            end <= start ||
            end > 43200) {
          throw const FormatException('Invalid subtitle resource clock');
        }
        previous = start;
        cues.add(
          LocalSubtitleCue(
            cue['index'] as int,
            start,
            end,
            cue['text'] as String,
          ),
        );
      }
      tracks.add(
        LocalSubtitleTrack(
          track['language'] as String,
          track['variantId'] as String?,
          track['version'] as String,
          track['alignmentReference'] as bool,
          track['generated'] as bool,
          List.unmodifiable(cues),
        ),
      );
    }
    final references = tracks.where((track) => track.reference).toList();
    if (references.length != 1 ||
        references.single.generated ||
        references.single.language != descriptor.sourceLanguage ||
        references.single.version != descriptor.referenceVersion) {
      throw const FormatException('Invalid subtitle acoustic reference');
    }
    return DownloadedSubtitleResource(
      descriptor,
      programmeKey,
      data['imdbId'] as String,
      List.unmodifiable(tracks),
    );
  }
}

/// Cache files contain immutable public resource data, never session tokens,
/// stream URLs, live offsets or ASR words. Fresh manifests authorize every use.
class LocalSubtitleResourceCache {
  LocalSubtitleResourceCache({Future<Directory> Function()? directory})
    : _directory =
          directory ??
          (() async => Directory(
            '${(await getApplicationCacheDirectory()).path}/subtitle-resources-v1',
          ));
  static final shared = LocalSubtitleResourceCache();
  final Future<Directory> Function() _directory;
  final _memory = <String, DownloadedSubtitleResource>{};
  final _pending = <String, Future<DownloadedSubtitleResource>>{};
  var downloads = 0, memoryHits = 0, diskHits = 0;

  Future<DownloadedSubtitleResource> load(
    SubtitleResourceDescriptor descriptor,
    String programmeKey,
    Future<Uint8List> Function() fetch,
  ) async {
    final key = jsonEncode([
      descriptor.id,
      descriptor.version,
      programmeKey,
      descriptor.referenceVersion,
      descriptor.sourceLanguage,
      descriptor.bytes,
      descriptor.variantIds.take(descriptor.original == null ? 3 : 1).toList(),
      descriptor.original?.imdbId,
      descriptor.original?.fileId,
      descriptor.original?.cueCount,
    ]);
    final known = _memory.remove(key);
    if (known != null &&
        known.descriptor.id == descriptor.id &&
        known.descriptor.referenceVersion == descriptor.referenceVersion &&
        known.descriptor.sourceLanguage == descriptor.sourceLanguage &&
        known.descriptor.bytes == descriptor.bytes &&
        (descriptor.original != null ||
            known.descriptor.variantIds.join(',') ==
                descriptor.variantIds.join(','))) {
      memoryHits++;
      _memory[key] = known;
      return descriptor.original == null
          ? known
          : DownloadedSubtitleResource(
              descriptor,
              programmeKey,
              known.imdbId,
              known.tracks,
            );
    }
    final pending = _pending[key];
    if (pending != null) {
      try {
        final loaded = await pending;
        return descriptor.original == null
            ? loaded
            : DownloadedSubtitleResource(
                descriptor,
                programmeKey,
                loaded.imdbId,
                loaded.tracks,
              );
      } on SubtitleResourceFetchCancelled {
        // Only an inherited playback cancellation may start a new request.
        // HTTP refusals and invalid files never become automatic retries.
        if (identical(_pending[key], pending)) _pending.remove(key);
        return load(descriptor, programmeKey, fetch);
      }
    }
    final future = _load(descriptor, programmeKey, fetch);
    _pending[key] = future;
    try {
      final result = await future;
      _memory[key] = result;
      while (_memory.length > 3) {
        _memory.remove(_memory.keys.first);
      }
      return result;
    } finally {
      if (identical(_pending[key], future)) _pending.remove(key);
    }
  }

  Future<DownloadedSubtitleResource> _load(
    SubtitleResourceDescriptor descriptor,
    String programmeKey,
    Future<Uint8List> Function() fetch,
  ) async {
    if (descriptor.original != null) {
      final raw = await fetch();
      downloads++;
      return DownloadedSubtitleResource.decode(raw, descriptor, programmeKey);
    }
    Directory? directory;
    try {
      directory = await _directory();
      final path = '${directory.path}/${descriptor.version}.json';
      if (await FileSystemEntity.type(path, followLinks: false) ==
          FileSystemEntityType.file) {
        final file = File(path);
        if (await file.length() == descriptor.bytes) {
          final result = DownloadedSubtitleResource.decode(
            await file.readAsBytes(),
            descriptor,
            programmeKey,
          );
          diskHits++;
          return result;
        }
      }
    } catch (_) {
      /* A corrupt or unavailable cache cannot grant playback. */
    }
    final raw = await fetch();
    downloads++;
    final result = DownloadedSubtitleResource.decode(
      raw,
      descriptor,
      programmeKey,
    );
    if (directory != null) {
      Directory? temporary;
      try {
        await directory.create(recursive: true);
        temporary = await directory.createTemp('.resource-');
        final file = await File(
          '${temporary.path}/body',
        ).writeAsBytes(raw, flush: true);
        final target = '${directory.path}/${descriptor.version}.json';
        if (!await File(target).exists()) await file.rename(target);
        final entries = <File>[];
        await for (final entry
            in directory.list(followLinks: false).take(128)) {
          if (entry is File &&
              RegExp(r'/[a-f0-9]{64}\.json$').hasMatch(entry.path)) {
            entries.add(entry);
          }
        }
        entries.sort(
          (a, b) => a.lastModifiedSync().compareTo(b.lastModifiedSync()),
        );
        var bytes = entries.fold<int>(0, (n, file) => n + file.lengthSync());
        while ((entries.length > 8 || bytes > 8 * 1024 * 1024) &&
            entries.isNotEmpty) {
          final old = entries.removeAt(0);
          bytes -= old.lengthSync();
          await old.delete();
        }
      } catch (_) {
        /* Resource use does not depend on a writable cache. */
      } finally {
        try {
          await temporary?.delete(recursive: true);
        } catch (_) {}
      }
    }
    return result;
  }
}
