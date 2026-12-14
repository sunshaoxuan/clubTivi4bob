import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:drift/native.dart';
import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/data/services/bobtv_api_client.dart';
import 'package:clubtivi/data/services/channel_inventory_sync_service.dart';

class _Api extends BobTvApiClient {
  final sent = <Map<String,Object?>>[];
  @override
  Future<List<Map<String,dynamic>>> uploadChannelEvents({required String fingerprint,required List<Map<String,Object?>> events}) async {
    sent.addAll(events);
    return [for(final e in events) {'id':e['id'],'status':'applied','revision':0}];
  }
}
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUp(()=>SharedPreferences.setMockInitialValues({}));
  test('user source health coalesces and sends only digest while metadata stays local', () async {
    final database=db.AppDatabase.forTesting(NativeDatabase.memory());
    final api=_Api();
    final sync=ChannelInventorySyncService(database:database,api:api,fingerprintOverride:'a'*64);
    addTearDown(() async {sync.dispose(); await database.close();});
    await database.upsertProvider(db.ProvidersCompanion.insert(id:'personal-source',name:'Personal',type:'m3u'));
    const url='https://media.example.org/live.m3u8';
    await database.upsertChannels([db.ChannelsCompanion.insert(id:'test-channel',providerId:'personal-source',name:'Personal channel',streamUrl:url)]);
    for(var i=0;i<3;i++) {await database.queueSharedEvent(url,'health',{'observation':'playback_failure','failureType':'route','failure':1});}
    expect((await database.pendingSharedEvents()).length,1);
    await sync.flushEvents();
    expect(api.sent.length,1);
    expect(api.sent.single['routeDigest'],matches(RegExp(r'^[a-f0-9]{64}$')));
    expect(api.sent.single.containsKey('url'),isFalse);
    expect(api.sent.toString(),isNot(contains('Personal')));
    expect(await database.pendingSharedEvents(),isEmpty);
  });
}
