import 'features/account/account_service.dart';
import 'data/services/bobtv_api_client.dart';
import 'dart:async';
import 'dart:io' show Directory, Platform;
import 'dart:ui' show PlatformDispatcher;

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:media_kit/media_kit.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:window_manager/window_manager.dart';

import 'app/app.dart';
import 'app/desktop_app_lifecycle.dart';
import 'app/server_epg_runtime_host.dart';
import 'core/app_diagnostics.dart';
import 'core/logo_image.dart';
import 'core/server_egress.dart';
import 'core/platform_info.dart';
import 'core/desktop_window_sizing.dart';
import 'data/services/client_fingerprint_service.dart';
import 'data/services/legacy_preferences_migration.dart';
import 'data/services/installation_registration_policy.dart';
import 'data/services/desktop_update_service.dart';

void main({VoidCallback? onBindingReady}) {
  ServerEgress.installGuard();
  final diagnostics = AppDiagnostics.instance;
  runZonedGuarded(
    () async {
      onBindingReady?.call();
      WidgetsFlutterBinding.ensureInitialized();
      BobTvApiClient.accountHeaders = () =>
          AccountService.instance.serviceHeaders;
      await InstallationRegistrationPolicy.instance.initialize();
      await diagnostics.initialize();
      await LegacyPreferencesMigration.run();
      await PlatformInfo.initialize();

      FlutterError.onError = (details) {
        diagnostics.recordError(
          'flutter_framework',
          details.exception,
          details.stack ?? StackTrace.current,
          fatal: details.silent == false,
        );
        FlutterError.presentError(details);
      };
      PlatformDispatcher.instance.onError = (error, stackTrace) {
        diagnostics.recordError('platform_dispatcher', error, stackTrace);
        return true;
      };

      try {
        final cache = await getApplicationCacheDirectory();
        LogoStore.instance = LogoStore(Directory(p.join(cache.path, 'logos')));
        unawaited(LogoStore.instance!.prune());
      } catch (error, stack) {
        diagnostics.recordError('logo_cache_folder', error, stack);
      }

      MediaKit.ensureInitialized();
      if (Platform.isWindows || Platform.isLinux || Platform.isMacOS) {
        await windowManager.ensureInitialized();
        if (Platform.isWindows || Platform.isMacOS) {
          await windowManager.setPreventClose(true);
        }
        await DesktopWindowSizing.instance.start();
      }
      diagnostics.log('flutter_ready', {
        'diagnosticDirectory': diagnostics.logDirectoryPath,
      });
      final preferences = await SharedPreferences.getInstance();
      runApp(
        ProviderScope(
          child: DesktopAppLifecycle(
            child: ServerEpgRuntimeHost(
              child: ClubTiviApp(preferences: preferences),
            ),
          ),
        ),
      );
      unawaited(ClientFingerprintService.instance.initialize());
      DesktopUpdateService.instance.start();
    },
    (error, stackTrace) {
      diagnostics.recordError('root_zone', error, stackTrace, fatal: true);
    },
  );
}
