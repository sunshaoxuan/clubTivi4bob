import 'dart:convert';

import 'package:clubtivi/app/resource_package_import_shortcut.dart';
import 'package:clubtivi/data/datasources/local/database.dart' as db;
import 'package:clubtivi/data/resource_package/resource_package.dart';
import 'package:clubtivi/data/resource_package/resource_package_store.dart';
import 'package:clubtivi/data/services/epg_refresh_service.dart';
import 'package:clubtivi/features/providers/provider_manager.dart';
import 'package:clubtivi/features/providers/add_provider_dialog.dart';
import 'package:drift/native.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

class PreviewManager extends ProviderManager {
  PreviewManager(super.database);
  final addresses = <String>[];

  @override
  Future<void> addResourcePackage({
    required String id,
    required String address,
    required ResourcePackage package,
  }) async {
    await ResourcePackageStore(
      database,
    ).apply(providerId: id, package: package, address: address, create: true);
  }

  @override
  Future<ResourcePackage> previewResourcePackage(String address) async {
    addresses.add(address);
    return ResourcePackage.parse(
      jsonEncode({
        'format': 'bobtv-resource',
        'schemaVersion': 1,
        'id': 'demo',
        'name': 'Demo',
        'revision': '1',
        'categories': [
          {'id': 'news', 'name': 'News'},
        ],
        'channels': [
          {
            'id': 'one',
            'name': 'One',
            'categoryId': 'news',
            'routes': [
              {'id': 'a', 'url': 'https://example.test/live.m3u8'},
            ],
          },
        ],
      }),
    );
  }
}

class QuietEpg extends EpgRefreshService {
  QuietEpg(super.database);
  @override
  Future<void> addDefaultSources() async {}
  @override
  Future<void> refreshAllSources({bool force = false}) async {}
}

void main() {
  for (final platform in [
    TargetPlatform.windows,
    TargetPlatform.macOS,
    TargetPlatform.android,
  ]) {
    testWidgets(
      'hidden anonymous import on $platform',
      (tester) async {
        final database = db.AppDatabase.forTesting(NativeDatabase.memory());
        addTearDown(database.close);
        final manager = PreviewManager(database);
        final navigatorKey = GlobalKey<NavigatorState>();
        var playerKeys = 0;
        await tester.pumpWidget(
          ProviderScope(
            overrides: [
              providerManagerProvider.overrideWithValue(manager),
              epgRefreshServiceProvider.overrideWithValue(QuietEpg(database)),
            ],
            child: MaterialApp(
              navigatorKey: navigatorKey,
              builder: (_, child) => ResourcePackageImportShortcut(
                navigatorKey: navigatorKey,
                child: child!,
              ),
              home: Scaffold(
                body: Focus(
                  autofocus: true,
                  onKeyEvent: (_, event) {
                    if (event is KeyDownEvent &&
                        event.logicalKey == LogicalKeyboardKey.keyI) {
                      playerKeys++;
                      return KeyEventResult.handled;
                    }
                    return KeyEventResult.ignored;
                  },
                  child: const Text('Home'),
                ),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();
        expect(
          find.byKey(const ValueKey('resource-package-url')),
          findsNothing,
        );
        expect(find.byType(IconButton), findsNothing);
        await tester.sendKeyEvent(LogicalKeyboardKey.keyI);
        expect(playerKeys, greaterThan(0));
        final previousKeys = playerKeys;
        final modifier = platform == TargetPlatform.macOS
            ? LogicalKeyboardKey.metaLeft
            : LogicalKeyboardKey.controlLeft;
        Future<void> shortcut() async {
          await tester.sendKeyDownEvent(modifier);
          await tester.sendKeyDownEvent(LogicalKeyboardKey.shiftLeft);
          await tester.sendKeyEvent(LogicalKeyboardKey.keyI);
          await tester.sendKeyUpEvent(LogicalKeyboardKey.shiftLeft);
          await tester.sendKeyUpEvent(modifier);
          await tester.pumpAndSettle();
        }

        await shortcut();
        expect(playerKeys, previousKeys);
        expect(
          find.byKey(const ValueKey('resource-package-url')),
          findsOneWidget,
        );
        expect(find.byKey(const ValueKey('source-type')), findsNothing);
        await shortcut();
        expect(
          find.byKey(const ValueKey('resource-package-url')),
          findsOneWidget,
        );
        await tester.enterText(
          find.byKey(const ValueKey('resource-package-url')),
          'https://example.test/demo.bobtv',
        );
        await tester.tap(find.byKey(const ValueKey('source-submit')));
        await tester.pumpAndSettle();
        expect(manager.addresses, ['https://example.test/demo.bobtv']);
        expect(
          find.byKey(const ValueKey('resource-package-confirm')),
          findsOneWidget,
        );
        expect(await database.getAllProviders(), isEmpty);
        // Dismissing the preview and page writes nothing, then the shortcut reopens.
        navigatorKey.currentState!.pop();
        await tester.pumpAndSettle();
        navigatorKey.currentState!.pop();
        await tester.pumpAndSettle();
        expect(await database.getAllProviders(), isEmpty);
        await shortcut();
        expect(
          find.byKey(const ValueKey('resource-package-url')),
          findsOneWidget,
        );
        await tester.enterText(
          find.byKey(const ValueKey('resource-package-url')),
          'https://example.test/demo.bobtv',
        );
        await tester.tap(find.byKey(const ValueKey('source-submit')));
        await tester.pumpAndSettle();
        await tester.tap(
          find.byKey(const ValueKey('resource-package-confirm')),
        );
        // SQLite runs outside the fake widget clock.
        await tester.runAsync(() async {
          await database
              .select(database.providers)
              .watch()
              .firstWhere((rows) => rows.isNotEmpty);
        });
        await tester.pumpAndSettle();
        final providers = await database.getAllProviders();
        expect(providers.single.type, 'resource');
        expect(providers.single.url, 'https://example.test/demo.bobtv');
        expect(
          (await database.getChannelsForProvider(
            providers.single.id,
          )).single.name,
          'One',
        );
        expect(
          find.byKey(const ValueKey('resource-package-url')),
          findsNothing,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pumpAndSettle();
        await shortcut();
        expect(tester.takeException(), isNull);
      },
      variant: TargetPlatformVariant({platform}),
      skip: const bool.fromEnvironment('BOBTV_APP_STORE'),
    );
  }
  testWidgets('ordinary source screen has no package entry', (tester) async {
    await tester.pumpWidget(
      ProviderScope(
        child: MaterialApp(
          home: Builder(
            builder: (context) => TextButton(
              onPressed: () => showAddProviderDialog(context),
              child: const Text('Open'),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('Open'));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('resource-package-url')), findsNothing);
    await tester.tap(find.byKey(const ValueKey('source-type')));
    await tester.pumpAndSettle();
    expect(find.text('BobTV 资源包'), findsNothing);
    expect(find.byIcon(Icons.upload_file), findsNothing);
  });

  testWidgets(
    'unsupported builds ignore the import chord',
    (tester) async {
      final navigatorKey = GlobalKey<NavigatorState>();
      await tester.pumpWidget(
        MaterialApp(
          navigatorKey: navigatorKey,
          builder: (_, child) => ResourcePackageImportShortcut(
            navigatorKey: navigatorKey,
            child: child!,
          ),
          home: const Scaffold(
            body: Focus(autofocus: true, child: Text('Home')),
          ),
        ),
      );
      await tester.pumpAndSettle();
      for (final modifier in [
        LogicalKeyboardKey.controlLeft,
        LogicalKeyboardKey.metaLeft,
      ]) {
        await tester.sendKeyDownEvent(modifier);
        await tester.sendKeyDownEvent(LogicalKeyboardKey.shiftLeft);
        await tester.sendKeyEvent(LogicalKeyboardKey.keyI);
        await tester.sendKeyUpEvent(LogicalKeyboardKey.shiftLeft);
        await tester.sendKeyUpEvent(modifier);
        await tester.pumpAndSettle();
      }
      expect(find.byKey(const ValueKey('resource-package-url')), findsNothing);
    },
    variant: TargetPlatformVariant({
      TargetPlatform.iOS,
      if (const bool.fromEnvironment('BOBTV_APP_STORE')) ...[
        TargetPlatform.windows,
        TargetPlatform.macOS,
        TargetPlatform.android,
      ],
    }),
  );
}
