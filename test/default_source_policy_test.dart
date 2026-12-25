@Tags(['private-default'])
library;

import 'package:clubtivi/core/user_source_policy.dart';
import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/data/services/bobtv_api_client.dart';
import 'package:clubtivi/data/services/channel_inventory_sync_service.dart';
import 'package:clubtivi/data/services/website_channel_catalog_service.dart';
import 'package:drift/native.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _NoNetworkApi extends BobTvApiClient {
  int calls = 0;

  Never forbidden() {
    calls++;
    throw StateError('Shipping private-source defaults must not call the API');
  }

  @override
  Future<List<String>> fetchCatalogBlockedRoutes() async => forbidden();

  @override
  Future<BobTvChannelCatalogManifest?> fetchChannelCatalogManifest() async =>
      forbidden();

  @override
  Future<int> uploadChannelInventory({
    required String fingerprint,
    required List<Map<String, Object?>> routes,
  }) async => forbidden();

  @override
  Future<List<Map<String, dynamic>>> uploadChannelEvents({
    required String fingerprint,
    required List<Map<String, Object?>> events,
  }) async => forbidden();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUp(() => SharedPreferences.setMockInitialValues({}));

  test('shipping defaults do not fetch or import the public catalog', () async {
    expect(UserSourcePolicy.enabled, isTrue);
    final database = db.AppDatabase.forTesting(NativeDatabase.memory());
    final api = _NoNetworkApi();
    final service = WebsiteChannelCatalogService(database: database, api: api);
    addTearDown(() async {
      service.dispose();
      api.close();
      await database.close();
    });
    expect(await service.sync(), 0);
    expect(await service.importBundled(), 0);
    expect(api.calls, 0);
    expect(await database.getAllProviders(), isEmpty);
  });

  test('shipping defaults do not upload inventory or pending edits', () async {
    final database = db.AppDatabase.forTesting(NativeDatabase.memory());
    final api = _NoNetworkApi();
    final service = ChannelInventorySyncService(
      database: database,
      api: api,
      fingerprintOverride: 'a' * 64,
    );
    addTearDown(() async {
      service.dispose();
      api.close();
      await database.close();
    });
    await service.sync();
    await service.syncLegacyInventoryOnce();
    expect(await service.flushEvents(), 0);
    expect(api.calls, 0);
  });

  test('iOS keeps the private-source boundary', () {
    final previous = debugDefaultTargetPlatformOverride;
    addTearDown(() => debugDefaultTargetPlatformOverride = previous);
    debugDefaultTargetPlatformOverride = TargetPlatform.iOS;
    expect(UserSourcePolicy.enabled, isTrue);
  });
}
