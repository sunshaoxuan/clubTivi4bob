import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

import '../datasources/parsers/xmltv_parser.dart';
import 'epg.dart';
import 'epg_title_rules.dart';
import 'catalog_epg_identity.dart';

const serverEpgSourceId = 'bobtv-server-epg';
const serverEpgManifestUrl = 'https://bobtv.briconbric.com/api/v1/epg/manifest';
final _digest = RegExp(r'^[a-f0-9]{64}$');

/// Scoped guides use a different public ID so older clients cannot map them
/// to every route of the parent channel. They remain valid v1 snapshots.
Map<String, dynamic>? serverEpgRouteBinding(Map channel) {
  if (!channel.containsKey('routeBinding')) return null;
  final binding = channel['routeBinding'];
  if (binding is! Map<String, dynamic> ||
      binding.length != 4 ||
      binding['schemaVersion'] != 1 ||
      !_text(binding['catalogChannelId'], 256) ||
      binding['catalogIdentityHash'] is! String ||
      !_digest.hasMatch(binding['catalogIdentityHash'] as String) ||
      binding['routes'] is! List ||
      (binding['routes'] as List).isEmpty ||
      (binding['routes'] as List).length > 100) {
    throw const FormatException('Invalid EPG route binding');
  }
  final material = <String>[
    binding['catalogChannelId'] as String,
    binding['catalogIdentityHash'] as String,
  ];
  String? previous;
  for (final route in binding['routes'] as List) {
    if (route is! Map ||
        route.length != 2 ||
        route['routeId'] is! String ||
        !RegExp(
          r'^[A-Za-z0-9_-]{1,128}$',
        ).hasMatch(route['routeId'] as String) ||
        route['urlSha256'] is! String ||
        !_digest.hasMatch(route['urlSha256'] as String) ||
        (previous != null &&
            previous.compareTo(route['routeId'] as String) >= 0)) {
      throw const FormatException('Invalid EPG route scope');
    }
    previous = route['routeId'] as String;
    material.add('$previous:${route['urlSha256']}');
  }
  if (channel['id'] !=
          'route-epg-${sha256.convert(utf8.encode(material.join('\n')))}' ||
      catalogEpgIdentityHash({...channel, 'id': binding['catalogChannelId']}) !=
          binding['catalogIdentityHash']) {
    throw const FormatException('EPG parent route identity mismatch');
  }
  return binding;
}

bool serverEpgMatchesRoute(
  Map metadata,
  String catalogId,
  String identityHash,
  String localRouteId,
  String streamUrl,
) {
  try {
    final binding = serverEpgRouteBinding(metadata);
    if (binding == null) {
      return metadata['id'] == catalogId &&
          metadata['catalogIdentityHash'] == identityHash;
    }
    if (binding['catalogChannelId'] != catalogId ||
        binding['catalogIdentityHash'] != identityHash) {
      return false;
    }
    final prefix = '$publicCatalogProviderId:';
    if (!localRouteId.startsWith(prefix)) return false;
    final routeId = localRouteId.substring(prefix.length);
    final hash = sha256.convert(utf8.encode(streamUrl)).toString();
    return (binding['routes'] as List).any(
      (r) => r['routeId'] == routeId && r['urlSha256'] == hash,
    );
  } on FormatException {
    return false;
  }
}

bool _validChannelList(Object? value) =>
    value == null ||
    value is Map &&
        value['sha256'] is String &&
        _digest.hasMatch(value['sha256'] as String) &&
        value['compressedBytes'] is int &&
        (value['compressedBytes'] as int) > 0 &&
        (value['compressedBytes'] as int) <= 8 * 1024 * 1024;

class ServerEpgManifest {
  ServerEpgManifest._(this.json);
  final Map<String, dynamic> json;
  String get version => json['version'] as String;
  String get sha256 => json['sha256'] as String;
  String get snapshotPath => json['snapshotUrl'] as String;
  int get compressedBytes => json['compressedBytes'] as int;

  /// Absent from a server that offers only the complete guide.
  Map? get _channelList => json['channelList'] as Map?;
  bool get offersChannels => _channelList != null;
  String? get channelListSha256 => _channelList?['sha256'] as String?;
  int? get channelListBytes => _channelList?['compressedBytes'] as int?;
  int get channelCount => json['channelCount'] as int;
  int get programmeCount => json['programmeCount'] as int;
  int get coverageEndUtc => json['coverageEndUtc'] as int;
  DateTime get generatedAt => DateTime.parse(json['generatedAt'] as String);

  static ServerEpgManifest? parse(Object? value) {
    if (value is! Map<String, dynamic> || value['schemaVersion'] != 1) {
      throw const FormatException('Unsupported EPG manifest');
    }
    if (value['version'] == null && value['channelCount'] == 0) return null;
    final version = value['version'];
    final hash = value['sha256'];
    final generated = value['generatedAt'];
    bool bounded(String key, int low, int high) =>
        value[key] is int &&
        (value[key] as int) >= low &&
        (value[key] as int) <= high;
    if (version is! String ||
        !RegExp(r'^epg-[a-f0-9]{64}$').hasMatch(version) ||
        hash is! String ||
        !_digest.hasMatch(hash) ||
        value['snapshotUrl'] != '/api/v1/epg/snapshots/$hash.json.gz' ||
        !bounded('compressedBytes', 1, 8 * 1024 * 1024) ||
        !_validChannelList(value['channelList']) ||
        !bounded('channelCount', 1, 10000) ||
        !bounded('programmeCount', 1, 200000) ||
        !bounded('coverageStartUtc', 0, 4102444800) ||
        !bounded('coverageEndUtc', 0, 4102444800) ||
        (value['coverageEndUtc'] as int) <=
            (value['coverageStartUtc'] as int) ||
        generated is! String ||
        !generated.endsWith('Z') ||
        DateTime.tryParse(generated) == null) {
      throw const FormatException('Invalid EPG manifest');
    }
    return ServerEpgManifest._(Map.unmodifiable(value));
  }
}

class ServerEpgSnapshot {
  const ServerEpgSnapshot(
    this.guide,
    this.identities, {
    this.attributions = const [],
    this.programmeIdentities = const [],
  });
  final XmltvResult guide;
  // Preserved for exact catalog-identity integration. Never fuzzy auto-mapped.
  final Map<String, Map<String, dynamic>> identities;
  final List<ServerEpgAttribution> attributions;
  final List<Map<String, Object?>> programmeIdentities;
}

/// Display-only metadata. The receiver never fetches attribution URLs.
class ServerEpgAttribution {
  ServerEpgAttribution._(this.json);
  final Map<String, dynamic> json;
  String get sourceId => json['sourceId'] as String;
  String get sourceLabel => json['sourceLabel'] as String;
  String get attributionUrl => json['attributionUrl'] as String;
  String get licenseUrl => json['licenseUrl'] as String;
  String get modificationNotice => json['modificationNotice'] as String;
  bool get shareAlikeRequired => json['shareAlikeRequired'] as bool;
  String get dataLicense => json['licenseUrl'] == 'https://data.gov.tw/license'
      ? 'Open Government Data License 1.0'
      : 'CC BY-SA 4.0';

  static ServerEpgAttribution parse(Object? value) {
    const keys = {
      'sourceId',
      'sourceLabel',
      'attributionUrl',
      'licenseUrl',
      'modificationNotice',
      'shareAlikeRequired',
    };
    if (value is! Map<String, dynamic> ||
        value.length != keys.length ||
        !value.keys.toSet().containsAll(keys) ||
        !_text(value['sourceId'], 128) ||
        !_text(value['sourceLabel'], 512) ||
        !_text(value['modificationNotice'], 512) ||
        !((value['shareAlikeRequired'] == true &&
                value['licenseUrl'] ==
                    'https://creativecommons.org/licenses/by-sa/4.0/') ||
            (value['shareAlikeRequired'] == false &&
                value['licenseUrl'] == 'https://data.gov.tw/license')) ||
        !_publicAttributionUrl(value['attributionUrl'])) {
      throw const FormatException('Invalid EPG data attribution');
    }
    return ServerEpgAttribution._(Map.unmodifiable(value));
  }
}

bool _publicAttributionUrl(Object? value) {
  if (!_text(value, 2048)) return false;
  final uri = Uri.tryParse(value as String);
  if (uri == null ||
      uri.scheme != 'https' ||
      uri.userInfo.isNotEmpty ||
      uri.hasPort ||
      uri.hasFragment ||
      !uri.host.contains('.') ||
      uri.host.endsWith('.local') ||
      uri.host.endsWith('.localhost') ||
      InternetAddress.tryParse(uri.host) != null) {
    return false;
  }
  return true;
}

/// Runs in a background isolate. Both compressed and expanded sizes are bounded.
Future<ServerEpgSnapshot> decodeServerEpg(Map<String, Object> message) async {
  final bytes = message['bytes'] as List<int>;
  final manifest = ServerEpgManifest.parse(message['manifest'])!;
  final now = message['nowUtc'] as int;
  if (bytes.length != manifest.compressedBytes ||
      sha256.convert(bytes).toString() != manifest.sha256) {
    throw const FormatException('EPG checksum mismatch');
  }
  if (manifest.coverageEndUtc <= now ||
      manifest.generatedAt.millisecondsSinceEpoch ~/ 1000 > now + 300) {
    throw const FormatException('Stale or future-dated EPG manifest');
  }
  final payload = await _expand(bytes, 32 * 1024 * 1024);
  if (payload is! Map ||
      payload['schemaVersion'] != 1 ||
      payload['version'] != manifest.version ||
      payload['channels'] is! List ||
      payload['programmes'] is! List ||
      (payload['channels'] as List).length != manifest.channelCount ||
      (payload['programmes'] as List).length != manifest.programmeCount) {
    throw const FormatException('Invalid EPG snapshot envelope');
  }
  final (identities, channels) = _channels(payload['channels'] as List);
  final attributions = _attributions(payload, identities);
  final programmes = <EpgProgramme>[];
  final programmeIdentities = <Map<String, Object?>>[];
  final byChannel = <String, List<EpgProgramme>>{};
  var minStart = 4102444800, maxStop = 0;
  for (final item in payload['programmes'] as List) {
    final identity = item is Map ? identities[item['channelId']] : null;
    programmeIdentities.add(
      _programmeIdentity(item, identity, attributions, now),
    );
    final start = item['startUtc'] as int, stop = item['stopUtc'] as int;
    final programme = EpgProgramme(
      channelId: item['channelId'] as String,
      sourceId: serverEpgSourceId,
      title: item['title'] as String,
      start: DateTime.fromMillisecondsSinceEpoch(start * 1000, isUtc: true),
      stop: DateTime.fromMillisecondsSinceEpoch(stop * 1000, isUtc: true),
    );
    (byChannel[programme.channelId] ??= []).add(programme);
    programmes.add(programme);
    if (start < minStart) minStart = start;
    if (stop > maxStop) maxStop = stop;
  }
  for (final id in identities.keys) {
    final rows = byChannel[id] ?? [];
    _requireOrdered(rows, now);
  }
  if (minStart != manifest.json['coverageStartUtc'] ||
      maxStop != manifest.coverageEndUtc) {
    throw const FormatException('EPG coverage mismatch');
  }
  final rejected = rejectedEpgRows(programmes);
  if (rejected.isNotEmpty) {
    removeEpgRows(programmes, rejected);
    removeEpgRows(programmeIdentities, rejected);
    final remaining = programmes
        .where((p) => p.start.millisecondsSinceEpoch ~/ 1000 > now)
        .map((p) => p.channelId)
        .toSet();
    if (remaining.isEmpty) {
      throw const FormatException('No usable EPG after title filtering');
    }
    identities.removeWhere((key, _) => !remaining.contains(key));
    channels.removeWhere((c) => !remaining.contains(c.id));
    programmes.removeWhere((p) => !remaining.contains(p.channelId));
    programmeIdentities.removeWhere(
      (p) => !remaining.contains(p['catalogChannelId']),
    );
  }
  return ServerEpgSnapshot(
    XmltvResult(channels: channels, programmes: programmes),
    Map.unmodifiable(identities),
    attributions: List.unmodifiable(attributions.values),
    programmeIdentities: List.unmodifiable(programmeIdentities),
  );
}

Future<Object?> _expand(List<int> bytes, int limit) async {
  final raw = BytesBuilder(copy: false);
  await for (final part in gzip.decoder.bind(Stream.value(bytes))) {
    if (raw.length + part.length > limit) {
      throw const FormatException('Expanded EPG exceeds limit');
    }
    raw.add(part);
  }
  return jsonDecode(utf8.decode(raw.takeBytes()));
}

(Map<String, Map<String, dynamic>>, List<EpgChannel>) _channels(List list) {
  final identities = <String, Map<String, dynamic>>{};
  final channels = <EpgChannel>[];
  for (final channel in list) {
    if (channel is! Map<String, dynamic> ||
        !_text(channel['id'], 256) ||
        !_text(channel['name'], 256) ||
        !_text(channel['sourceId'], 128) ||
        !_text(channel['originalChannelId'], 256) ||
        channel['catalogIdentityHash'] is! String ||
        !_digest.hasMatch(channel['catalogIdentityHash'] as String) ||
        channel['confidence'] is! num ||
        !(channel['confidence'] as num).isFinite ||
        (channel['confidence'] as num) < .95 ||
        (channel['confidence'] as num) > 1 ||
        identities.containsKey(channel['id'])) {
      throw const FormatException('Invalid or duplicate EPG identity');
    }
    final id = channel['id'] as String;
    if (catalogEpgIdentityHash(channel) != channel['catalogIdentityHash']) {
      throw const FormatException('EPG catalog identity fingerprint mismatch');
    }
    serverEpgRouteBinding(channel);
    identities[id] = Map.unmodifiable(channel);
    channels.add(
      EpgChannel(
        id: id,
        sourceId: serverEpgSourceId,
        displayNames: [channel['name'] as String],
      ),
    );
  }
  return (identities, channels);
}

Map<String, ServerEpgAttribution> _attributions(
  Map payload,
  Map<String, Map<String, dynamic>> identities,
) {
  final attributionRows = payload.containsKey('dataAttributions')
      ? payload['dataAttributions']
      : const [];
  if (attributionRows is! List || attributionRows.length > 256) {
    throw const FormatException('Invalid EPG attribution list');
  }
  final sources = identities.values.map((v) => v['sourceId']).toSet();
  final attributions = <String, ServerEpgAttribution>{};
  for (final raw in attributionRows) {
    final credit = ServerEpgAttribution.parse(raw);
    if (!sources.contains(credit.sourceId) ||
        attributions.containsKey(credit.sourceId)) {
      throw const FormatException('Duplicate or unrelated EPG attribution');
    }
    attributions[credit.sourceId] = credit;
  }
  return attributions;
}

Map<String, Object?> _programmeIdentity(
  Object? item,
  Map<String, dynamic>? identity,
  Map<String, ServerEpgAttribution> attributions,
  int now,
) {
  if (item is! Map ||
      identity == null ||
      item['sourceId'] != identity['sourceId'] ||
      item['originalChannelId'] != identity['originalChannelId'] ||
      !_text(item['title'], 512) ||
      item['startUtc'] is! int ||
      item['stopUtc'] is! int ||
      item['provenance'] is! Map) {
    throw const FormatException('Invalid EPG programme identity');
  }
  final dataLicense = (item['provenance'] as Map)['dataLicense'];
  final credit = attributions[item['sourceId']];
  if (((dataLicense == 'CC BY-SA 4.0' ||
              dataLicense == 'Open Government Data License 1.0') &&
          credit == null) ||
      (credit != null && dataLicense != credit.dataLicense) ||
      (dataLicense is String &&
          dataLicense.startsWith('CC BY-SA') &&
          dataLicense != 'CC BY-SA 4.0')) {
    throw const FormatException(
      'EPG programme attribution missing or mismatched',
    );
  }
  final start = item['startUtc'] as int, stop = item['stopUtc'] as int;
  if (start < 0 ||
      stop <= start ||
      stop - start > 86400 ||
      stop > 4102444800 ||
      start > now + 14 * 86400 ||
      stop < now - 2 * 86400) {
    throw const FormatException('Invalid EPG UTC interval');
  }
  final provenance = item['provenance'] as Map;
  String? factualId(String key, RegExp pattern) {
    final value = provenance[key];
    return value is String && pattern.hasMatch(value) ? value : null;
  }

  final event = factualId('sourceEventId', RegExp(r'^[A-Za-z0-9_.:-]{1,128}$'));
  final movieId = factualId('movieId', RegExp(r'^[a-z0-9-]{1,200}$'));
  final episodeId = factualId('episodeId', RegExp(r'^[a-z0-9-]{1,200}$'));
  final episodeLabel = provenance['episodeLabel'];
  return {
    'key':
        '${item['sourceId']}:${item['originalChannelId']}:${event ?? start}:$stop:${movieId ?? episodeId ?? '-'}',
    'catalogChannelId': item['channelId'],
    'programmeSourceId': item['sourceId'],
    'originalChannelId': item['originalChannelId'],
    'sourceEventId': event,
    'movieId': movieId,
    'episodeId': episodeId,
    'seasonId': factualId('seasonId', RegExp(r'^[a-z0-9-]{1,200}$')),
    'episodeLabel': episodeLabel is String && episodeLabel.length <= 512
        ? episodeLabel
        : null,
    'marketCode': factualId('marketCode', RegExp(r'^[a-z]{2}$')),
    'serviceId': provenance['serviceId'] is int
        ? provenance['serviceId']
        : null,
    'title': item['title'],
    'startUtc': start,
    'stopUtc': stop,
    'clockIsSubtitleOffset': false,
  };
}

void _requireOrdered(List<EpgProgramme> rows, int now) {
  rows.sort((a, b) => a.start.compareTo(b.start));
  var hasNext = false;
  DateTime? previousStop;
  for (final row in rows) {
    if (previousStop != null && row.start.isBefore(previousStop)) {
      throw const FormatException('Overlapping or duplicate EPG programmes');
    }
    previousStop = row.stop;
    final start = row.start.millisecondsSinceEpoch ~/ 1000;
    hasNext |= start > now;
  }
  // An explicit source gap at now must not discard its real future entries.
  // Current-programme queries keep the gap empty; no placeholder is added.
  if (!hasNext) {
    throw const FormatException('EPG channel lacks future data');
  }
}

/// The channels of a guide without their programmes, so that a channel can be
/// matched and offered before anything of it has been fetched.
Future<ServerEpgSnapshot> decodeServerEpgChannels(
  Map<String, Object> message,
) async {
  final bytes = message['bytes'] as List<int>;
  final manifest = ServerEpgManifest.parse(message['manifest'])!;
  if (bytes.length != manifest.channelListBytes ||
      sha256.convert(bytes).toString() != manifest.channelListSha256) {
    throw const FormatException('EPG channel list checksum mismatch');
  }
  final payload = await _expand(bytes, 32 * 1024 * 1024);
  if (payload is! Map ||
      payload['schemaVersion'] != 1 ||
      payload['channels'] is! List ||
      (payload['channels'] as List).length != manifest.channelCount) {
    throw const FormatException('Invalid EPG channel list');
  }
  final (identities, channels) = _channels(payload['channels'] as List);
  return ServerEpgSnapshot(
    XmltvResult(channels: channels, programmes: const []),
    Map.unmodifiable(identities),
    attributions: List.unmodifiable(_attributions(payload, identities).values),
  );
}

class ServerEpgChannelProgrammes {
  const ServerEpgChannelProgrammes(this.programmes, this.identities);
  final List<EpgProgramme> programmes;
  final List<Map<String, Object?>> identities;
  int get lastStart => programmes.last.start.millisecondsSinceEpoch ~/ 1000;
  int get coverageEnd => programmes.last.stop.millisecondsSinceEpoch ~/ 1000;
}

class ServerEpgProgrammes {
  const ServerEpgProgrammes(this.version, this.channels);
  final String version;
  final Map<String, ServerEpgChannelProgrammes> channels;
}

/// Each channel stands on its own: one with invalid rows is left out and the
/// others are still used. Every rule of the complete guide applies to its rows.
Future<ServerEpgProgrammes> decodeServerEpgProgrammes(
  Map<String, Object> message,
) async {
  final now = message['nowUtc'] as int;
  final identities = message['identities'] as Map<String, Map<String, dynamic>>;
  final credits = {
    for (final raw in message['attributions'] as List)
      (raw as Map)['sourceId'] as String: ServerEpgAttribution.parse(raw),
  };
  final payload = await _expand(
    message['bytes'] as List<int>,
    16 * 1024 * 1024,
  );
  if (payload is! Map ||
      payload['schemaVersion'] != 1 ||
      payload['version'] is! String ||
      !RegExp(r'^epg-[a-f0-9]{64}$').hasMatch(payload['version'] as String) ||
      payload['programmes'] is! Map) {
    throw const FormatException('Invalid EPG programmes envelope');
  }
  final result = <String, ServerEpgChannelProgrammes>{};
  for (final entry in (payload['programmes'] as Map).entries) {
    final id = entry.key as String;
    final identity = identities[id];
    if (identity == null || entry.value is! List) continue;
    try {
      final rows = <EpgProgramme>[];
      final facts = <Map<String, Object?>>[];
      for (final item in entry.value as List) {
        // The oldest rows may have left the window since they were published.
        if (item is Map &&
            item['stopUtc'] is int &&
            (item['stopUtc'] as int) < now - 2 * 86400) {
          continue;
        }
        final fact = _programmeIdentity(item, identity, credits, now);
        if (fact['catalogChannelId'] != id) {
          throw const FormatException('Invalid EPG programme identity');
        }
        facts.add(fact);
        rows.add(
          EpgProgramme(
            channelId: id,
            sourceId: serverEpgSourceId,
            title: fact['title'] as String,
            start: DateTime.fromMillisecondsSinceEpoch(
              (fact['startUtc'] as int) * 1000,
              isUtc: true,
            ),
            stop: DateTime.fromMillisecondsSinceEpoch(
              (fact['stopUtc'] as int) * 1000,
              isUtc: true,
            ),
          ),
        );
      }
      final rejected = rejectedEpgRows(rows);
      removeEpgRows(rows, rejected);
      removeEpgRows(facts, rejected);
      _requireOrdered(rows, now);
      result[id] = ServerEpgChannelProgrammes(rows, facts);
    } on FormatException {
      continue;
    }
  }
  return ServerEpgProgrammes(payload['version'] as String, result);
}

bool _text(Object? value, int max) =>
    value is String &&
    value.trim().isNotEmpty &&
    value.length <= max &&
    !RegExp(r'[\x00-\x1f\x7f]').hasMatch(value);
