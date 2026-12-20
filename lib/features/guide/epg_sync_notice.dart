import 'dart:async';

import 'package:flutter/foundation.dart' show ValueListenable;
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../app/bobtv_palette.dart';
import '../../core/i18n/app_language.dart';
import '../../data/services/epg_refresh_service.dart';
import '../../data/services/server_epg_runtime.dart';
import '../../data/services/server_epg_sync_service.dart';

/// Explains an empty programme guide while it downloads or after a failure.
/// It observes the running services and never starts a receiver by itself.
class EpgSyncNotice extends ConsumerWidget {
  const EpgSyncNotice({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final server = ref.exists(serverEpgRuntimeProvider)
        ? ref.read(serverEpgRuntimeProvider).service
        : null;
    final sources = ref.exists(epgRefreshServiceProvider)
        ? ref.read(epgRefreshServiceProvider)
        : null;
    return EpgSyncNoticeBar(
      server: server?.state,
      sources: sources?.state,
      onRetry: () {
        if (server?.state.value.phase == 'failed') unawaited(server!.retry());
        if (sources?.state.value.failed.isNotEmpty ?? false) {
          unawaited(sources!.retryFailed());
        }
      },
    );
  }
}

class EpgSyncNoticeBar extends StatelessWidget {
  const EpgSyncNoticeBar({
    super.key,
    required this.server,
    required this.sources,
    required this.onRetry,
    this.now,
  });
  final ValueListenable<ServerEpgSyncStatus>? server;
  final ValueListenable<EpgRefreshStatus>? sources;
  final VoidCallback onRetry;
  final DateTime Function()? now;

  String? _failure(BuildContext context) {
    final status = server?.value;
    if (status?.phase == 'failed') {
      final cached =
          status!.version != null &&
          !status.expiredAt(now?.call() ?? DateTime.now());
      return AppMessages.text(
        context,
        cached ? '节目表更新失败，暂用已有节目表，稍后自动重试' : '节目表下载失败，稍后自动重试',
      );
    }
    final failed = sources?.value.failed.values ?? const <String>[];
    if (failed.isEmpty) return null;
    return AppMessages.text(context, '节目表“{0}”下载失败，稍后自动重试', [
      failed.join(', '),
    ]);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([server, sources]),
    builder: (context, _) {
      final syncing =
          (server?.value.syncing ?? false) || (sources?.value.syncing ?? false);
      final message = syncing
          ? AppMessages.text(context, '节目表同步中…')
          : _failure(context);
      if (message == null) return const SizedBox.shrink();
      return Padding(
        padding: const EdgeInsets.fromLTRB(12, 0, 12, 4),
        child: Material(
          color: BobTvPalette.raised,
          borderRadius: BorderRadius.circular(8),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 2),
            child: ConstrainedBox(
              constraints: const BoxConstraints(minHeight: 32),
              child: Row(
                children: [
                  if (syncing)
                    const SizedBox(
                      width: 14,
                      height: 14,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  else
                    const Icon(
                      Icons.cloud_off_rounded,
                      size: 16,
                      color: Colors.amber,
                    ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Semantics(
                      liveRegion: true,
                      child: Text(
                        message,
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          color: Colors.white70,
                          fontSize: 12,
                        ),
                      ),
                    ),
                  ),
                  if (!syncing)
                    TextButton(
                      key: const ValueKey('epg-sync-retry'),
                      onPressed: onRetry,
                      style: TextButton.styleFrom(
                        minimumSize: const Size(48, 32),
                        padding: const EdgeInsets.symmetric(horizontal: 8),
                        tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                      ),
                      child: Text(AppMessages.text(context, '立即重试')),
                    ),
                ],
              ),
            ),
          ),
        ),
      );
    },
  );
}
