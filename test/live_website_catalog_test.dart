import 'package:flutter_test/flutter_test.dart';
import 'package:flutter/foundation.dart' show debugPrint;
import 'dart:convert';
import 'dart:io';
import 'package:clubtivi/data/services/channel_category_classifier.dart';
import 'package:clubtivi/data/services/bobtv_api_client.dart';
import 'package:clubtivi/data/services/website_channel_catalog_service.dart';
import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:drift/native.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:crypto/crypto.dart';

class _UpgradeApi extends BobTvApiClient {
  _UpgradeApi(this.payload);
  final Map<String, dynamic> payload;
  bool baseline = true;
  List<int> get bytes => gzip.encode(utf8.encode(jsonEncode(payload)));

  @override
  Future<BobTvChannelCatalogManifest?> fetchChannelCatalogManifest() async {
    if (!baseline) return super.fetchChannelCatalogManifest();
    final digest = sha256.convert(bytes).toString();
    return BobTvChannelCatalogManifest(
      version: payload['version'] as String,
      channelCount: (payload['channels'] as List).length,
      routeCount: (payload['channels'] as List).fold<int>(
        0,
        (count, channel) => count + (channel['routes'] as List).length,
      ),
      snapshotPath: '/api/v1/channel-catalog/snapshots/$digest.json.gz',
      compressedBytes: bytes.length,
      sha256: digest,
    );
  }

  @override
  Future<List<int>> downloadChannelCatalog(
    BobTvChannelCatalogManifest manifest,
  ) async => baseline ? bytes : super.downloadChannelCatalog(manifest);
}

void main() {
  const runLive = bool.fromEnvironment('BOBTV_LIVE_TEST');
  const baselinePath = String.fromEnvironment('BOBTV_CATALOG_BASELINE');
  const aiBaselinePath = String.fromEnvironment('BOBTV_AI_CATALOG_BASELINE');
  const aiRouteId = String.fromEnvironment('BOBTV_AI_ROUTE_ID');
  test(
    'production catalog manifest and snapshot pass client validation',
    () async {
      final api = BobTvApiClient();
      addTearDown(api.close);
      final manifest = await api.fetchChannelCatalogManifest();
      expect(manifest, isNotNull);
      expect(manifest!.channelCount, greaterThan(0));
      expect(manifest.routeCount, greaterThanOrEqualTo(manifest.channelCount));
      final bytes = await api.downloadChannelCatalog(manifest);
      expect(bytes.length, manifest.compressedBytes);
      final payload = jsonDecode(utf8.decode(gzip.decode(bytes))) as Map;
      final rejectedNames = <String>{};
      for (final channel in payload['channels'] as List) {
        for (final route in channel['routes'] as List) {
          if (ChannelCategoryClassifier.isClearlyNonTelevisionRoute(
            name: channel['name'] as String,
            groupTitle: '其他',
            streamUrl: route['url'] as String,
          )) {
            rejectedNames.add(channel['name'] as String);
          }
        }
      }
      expect(
        rejectedNames,
        isEmpty,
        reason: 'Published routes must satisfy client policy',
      );
    },
    skip: !runLive,
  );

  test(
    'existing client receives new upstream routes and retains favorites',
    () async {
      SharedPreferences.setMockInitialValues({});
      final before =
          jsonDecode(await File(baselinePath).readAsString())
              as Map<String, dynamic>;
      final api = _UpgradeApi(before);
      final database = db.AppDatabase.forTesting(NativeDatabase.memory());
      final service = WebsiteChannelCatalogService(
        database: database,
        api: api,
      );
      addTearDown(() async {
        service.dispose();
        await database.close();
      });
      expect(
        await service.sync(),
        greaterThan(0),
        reason: '${service.lastError}',
      );
      final oldRows = await database.getChannelsForProvider(
        WebsiteChannelCatalogService.providerId,
      );
      api.baseline = false;
      final manifest = (await api.fetchChannelCatalogManifest())!;
      final after =
          jsonDecode(
                utf8.decode(
                  gzip.decode(await api.downloadChannelCatalog(manifest)),
                ),
              )
              as Map;
      final previous = {
        for (final c in before['channels'] as List) c['id']: c as Map,
      };
      final grown = (after['channels'] as List).cast<Map>().firstWhere((c) {
        final old = previous[c['id']];
        if (old == null) return false;
        final urls = (old['routes'] as List).map((r) => r['url']).toSet();
        return (c['routes'] as List).any(
          (r) =>
              !urls.contains(r['url']) &&
              (r['origins'] as List? ?? []).isNotEmpty,
        );
      });
      final oldUrls = (previous[grown['id']]!['routes'] as List)
          .map((r) => r['url'])
          .toSet();
      final stillPresent = (grown['routes'] as List)
          .map((r) => r['url'])
          .toSet();
      final favorite = oldRows.firstWhere(
        (r) =>
            oldUrls.contains(r.streamUrl) && stillPresent.contains(r.streamUrl),
      );
      await database.toggleFavorite(favorite.id);
      expect(
        await service.sync(),
        greaterThan(0),
        reason: '${service.lastError}',
      );
      final updated = await database.getChannelsForProvider(
        WebsiteChannelCatalogService.providerId,
      );
      final kept = updated.singleWhere((r) => r.id == favorite.id);
      expect(kept.favorite, isTrue);
      final newUrls = (grown['routes'] as List)
          .map((r) => r['url'])
          .where((url) => !oldUrls.contains(url))
          .toSet();
      final received = updated.where((r) => newUrls.contains(r.streamUrl));
      expect(received, isNotEmpty);
      expect(
        received.every(
          (r) => r.name == kept.name && r.groupTitle == kept.groupTitle,
        ),
        isTrue,
      );
      expect(await service.sync(), 0);
      debugPrint(
        'Upgrade client: ${grown['name']}, ${received.length} new routes, favorite retained',
      );
    },
    skip: !runLive || baselinePath.isEmpty,
  );

  test(
    'existing client receives AI identity updates and retains favorites',
    () async {
      SharedPreferences.setMockInitialValues({});
      final before =
          jsonDecode(await File(aiBaselinePath).readAsString())
              as Map<String, dynamic>;
      Map channelForRoute(Map payload) =>
          (payload['channels'] as List).cast<Map>().singleWhere(
            (channel) => (channel['routes'] as List).any(
              (route) => route['id'] == aiRouteId,
            ),
          );
      final previous = channelForRoute(before);
      final api = _UpgradeApi(before);
      final database = db.AppDatabase.forTesting(NativeDatabase.memory());
      final service = WebsiteChannelCatalogService(
        database: database,
        api: api,
      );
      addTearDown(() async {
        service.dispose();
        await database.close();
      });
      expect(
        await service.sync(),
        greaterThan(0),
        reason: '${service.lastError}',
      );
      final id = '${WebsiteChannelCatalogService.providerId}:$aiRouteId';
      final oldRows = await database.getChannelsForProvider(
        WebsiteChannelCatalogService.providerId,
      );
      final original = oldRows.singleWhere((row) => row.id == id);
      await database.toggleFavorite(id);
      api.baseline = false;
      final manifest = (await api.fetchChannelCatalogManifest())!;
      final after =
          jsonDecode(
                utf8.decode(
                  gzip.decode(await api.downloadChannelCatalog(manifest)),
                ),
              )
              as Map;
      final target = channelForRoute(after);
      expect(target['countryCode'], isNotNull);
      expect(
        [
          'id',
          'name',
          'categoryId',
          'countryCode',
          'regionCode',
        ].any((key) => target[key] != previous[key]),
        isTrue,
        reason: 'The selected AI route must have a real identity update',
      );
      expect(
        await service.sync(),
        greaterThan(0),
        reason: '${service.lastError}',
      );
      final updated = await database.getChannelsForProvider(
        WebsiteChannelCatalogService.providerId,
      );
      final kept = updated.singleWhere((row) => row.id == id);
      expect(kept.name, target['name']);
      expect(kept.streamUrl, original.streamUrl);
      expect(kept.favorite, isTrue);
      expect(kept.groupTitle, isNot(contains('待识别')));
      expect(await service.sync(), 0);
      debugPrint(
        'AI client sync: ${kept.name}, ${kept.groupTitle}, favorite retained',
      );
    },
    skip: !runLive || aiBaselinePath.isEmpty || aiRouteId.isEmpty,
  );

  test(
    'fresh client initializes classified CCTV cards from production',
    () async {
      SharedPreferences.setMockInitialValues({});
      final database = db.AppDatabase.forTesting(NativeDatabase.memory());
      final service = WebsiteChannelCatalogService(database: database);
      addTearDown(() async {
        service.dispose();
        await database.close();
      });
      final imported = await service.sync();
      expect(imported, greaterThan(0), reason: '${service.lastError}');
      final channels = await database.getChannelsForProvider(
        WebsiteChannelCatalogService.providerId,
      );
      expect(channels.where((row) => row.groupTitle == '中国 / 央视'), isNotEmpty);
      final checks = await database.getAllStreamChecks();
      expect(
        checks.where((row) => row.lastSuccessAt != null && !row.retired),
        isNotEmpty,
      );
      debugPrint(
        'Fresh client: ${channels.length} shared routes, ${checks.length} verification records',
      );
    },
    skip: !runLive,
  );
}
