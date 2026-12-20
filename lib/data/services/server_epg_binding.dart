import 'dart:convert';
import 'package:drift/drift.dart';

import '../datasources/local/database.dart' as db;
import '../models/catalog_epg_identity.dart';
import '../models/server_epg_snapshot.dart';
import '../resource_package/resource_package.dart';
import 'local_epg_binding.dart';

/// Only exact, reviewed public catalog identities may select the managed guide.
class ServerEpgBinding {
  ServerEpgBinding(this.database);
  final db.AppDatabase database;

  /// The reference catalog is fetched from BobTV, never from the user's source.
  /// Only the exact URL may select a guide, with route-scoped guides additionally
  /// requiring the published route ID and digest.
  Future<void> reconcileUserRoutes(
    ResourcePackage? catalog, {
    bool enabled = true,
  }) => database.transaction(() async {
    final mappings =
        await (database.select(database.epgMappings)..where(
              (row) =>
                  row.epgSourceId.equals(serverEpgSourceId) &
                  row.source.equals('server_route') &
                  row.locked.equals(false),
            ))
            .get();
    final previous = {
      for (final mapping in mappings) mapping.channelId: mapping,
    };
    final valid = <String>{};
    final updates = <db.EpgMappingsCompanion>[];
    if (enabled && catalog != null) {
      final guides = <String, List<({String id, Map metadata})>>{};
      final identities = await database
          .customSelect(
            '''
        SELECT e.id, i.metadata FROM server_epg_identities i
        JOIN epg_channels e ON e.channel_id=i.channel_id AND e.source_id=?
      ''',
            variables: [Variable(serverEpgSourceId)],
          )
          .get();
      for (final row in identities) {
        final metadata = jsonDecode(row.read<String>('metadata')) as Map;
        final scope = serverEpgRouteBinding(metadata);
        final channelId =
            (scope?['catalogChannelId'] ?? metadata['id']) as String;
        (guides[channelId] ??= []).add((
          id: row.read<String>('id'),
          metadata: metadata,
        ));
      }
      final byUrl = <String, Set<String>>{};
      for (final channel in catalog.channels) {
        final candidates = guides[channel.id];
        if (candidates == null) continue;
        for (final route in channel.routes.entries) {
          final url = route.value.toString();
          final scoped = <String>{};
          final general = <String>{};
          for (final guide in candidates) {
            final scope = serverEpgRouteBinding(guide.metadata);
            if (guide.metadata['name'] != channel.name) continue;
            if (scope == null) {
              general.add(guide.id);
            } else if (serverEpgMatchesRoute(
              guide.metadata,
              channel.id,
              scope['catalogIdentityHash'] as String,
              '$publicCatalogProviderId:${route.key}',
              url,
            )) {
              scoped.add(guide.id);
            }
          }
          (byUrl[url] ??= {}).addAll(scoped.isEmpty ? general : scoped);
        }
      }
      final channels = await database
          .customSelect(
            '''
        SELECT c.id,c.provider_id,c.stream_url
        FROM channels c JOIN providers p ON p.id=c.provider_id AND p.enabled=1
        LEFT JOIN epg_mappings m ON m.channel_id=c.id AND m.provider_id=c.provider_id
        WHERE c.provider_id<>? AND (m.channel_id IS NULL OR
          (m.locked=0 AND m.source='server_route' AND m.epg_source_id=?))
      ''',
            variables: [
              Variable(publicCatalogProviderId),
              Variable(serverEpgSourceId),
            ],
          )
          .get();
      for (final channel in channels) {
        final matches = byUrl[channel.read<String>('stream_url')];
        if (matches == null || matches.length != 1) continue;
        final id = channel.read<String>('id');
        valid.add(id);
        if (previous[id]?.epgChannelId == matches.single) continue;
        updates.add(
          db.EpgMappingsCompanion.insert(
            channelId: id,
            providerId: channel.read<String>('provider_id'),
            epgChannelId: matches.single,
            epgSourceId: serverEpgSourceId,
            confidence: const Value(1),
            source: const Value('server_route'),
          ),
        );
      }
    }
    for (final mapping in mappings) {
      if (!valid.contains(mapping.channelId)) {
        await database.deleteMapping(mapping.channelId, mapping.providerId);
      }
    }
    await database.upsertMappings(updates);
  });

  Future<String?> catalogIdentityVersion() async =>
      (await database
              .customSelect(
                'SELECT version FROM catalog_epg_identity_version WHERE id=1',
              )
              .getSingleOrNull())
          ?.read<String>('version');

  Future<bool> hasPresentationContext() async =>
      (await database
              .customSelect(
                'SELECT 1 FROM catalog_epg_routes r LEFT JOIN catalog_presentation_context p '
                'ON p.local_channel_id=r.local_channel_id WHERE p.local_channel_id IS NULL LIMIT 1',
              )
              .get())
          .isEmpty;

  /// Called within the same transaction as a public-catalog import.
  Future<void> replaceCatalogIdentities(
    String version,
    List<Map<String, Object?>> records,
  ) async {
    await database.customStatement('DELETE FROM catalog_epg_routes');
    await database.customStatement('DELETE FROM catalog_route_categories');
    await database.customStatement('DELETE FROM catalog_presentation_context');
    await database.batch((batch) {
      for (final row in records) {
        batch.customStatement(
          'INSERT INTO catalog_epg_routes VALUES(?,?,?,?,?,?)',
          [
            '$publicCatalogProviderId:${row['routeId']}',
            row['catalogChannelId'],
            row['catalogIdentityHash'],
            row['name'],
            row['epgId'],
            row['group'],
          ],
        );
        batch.customStatement(
          'INSERT INTO catalog_presentation_context VALUES(?,?,?)',
          [
            '$publicCatalogProviderId:${row['routeId']}',
            row['countryCode'],
            row['regionCode'],
          ],
        );
        batch.customStatement(
          'INSERT INTO catalog_route_categories VALUES(?,?)',
          [
            '$publicCatalogProviderId:${row['routeId']}',
            jsonEncode(row['groups'] ?? [row['group']]),
          ],
        );
      }
    });
    await database.customStatement(
      'INSERT OR REPLACE INTO catalog_epg_identity_version VALUES(1,?)',
      [version],
    );
  }

  /// This operation is local only and never uploads favorites or private URLs.
  /// All manual/locked mappings and mappings to other sources are preserved.
  Future<int> reconcile() => database.transaction(() async {
    final owned =
        await (database.select(database.epgMappings)..where(
              (row) =>
                  row.epgSourceId.equals(serverEpgSourceId) &
                  row.providerId.equals(publicCatalogProviderId) &
                  row.source.equals('server') &
                  row.locked.equals(false),
            ))
            .get();
    final previous = {for (final mapping in owned) mapping.channelId: mapping};
    final source = (await database.getAllEpgSources())
        .where((s) => s.id == serverEpgSourceId)
        .firstOrNull;
    final usable =
        source != null && source.enabled && source.url == serverEpgManifestUrl;
    final rows = !usable
        ? <QueryRow>[]
        : await database
              .customSelect(
                '''
      -- Expand each identity once, keeping both direct and route-specific
      -- matches. UNION removes duplicate keys when both IDs are identical.
      WITH identity_keys(catalog_id,channel_id) AS (
        SELECT channel_id,channel_id FROM server_epg_identities
        UNION
        SELECT json_extract(metadata,'\$.routeBinding.catalogChannelId'),channel_id
        FROM server_epg_identities WHERE json_type(metadata,'\$.routeBinding.catalogChannelId')='text'
      )
      SELECT r.local_channel_id,r.catalog_channel_id,r.identity_hash,
        e.id AS local_epg_channel_id,
        r.name AS catalog_name,r.epg_id AS catalog_epg_id,r.group_name,
        c.name,c.tvg_id,c.group_title,c.stream_url,i.metadata,
        m.channel_id AS mapped_channel,m.epg_source_id AS mapped_source,
        m.source AS mapping_kind,m.locked AS mapping_locked
      FROM catalog_epg_routes r JOIN channels c ON c.id=r.local_channel_id
      JOIN identity_keys k ON k.catalog_id=r.catalog_channel_id
      JOIN server_epg_identities i ON i.channel_id=k.channel_id
      JOIN epg_channels e ON e.channel_id=i.channel_id AND e.source_id=?
      LEFT JOIN epg_mappings m ON m.channel_id=c.id AND m.provider_id=c.provider_id
      WHERE c.provider_id=?
    ''',
                variables: [
                  Variable(serverEpgSourceId),
                  Variable(publicCatalogProviderId),
                ],
              )
              .get();
    final bindings = <db.EpgMappingsCompanion>[];
    final valid = <String>{};
    for (final row in rows) {
      final alreadyMapped = row.readNullable<String>('mapped_channel') != null;
      final ours =
          row.readNullable<String>('mapped_source') == serverEpgSourceId &&
          row.readNullable<String>('mapping_kind') == 'server' &&
          row.readNullable<int>('mapping_locked') == 0;
      final localFallback =
          row.readNullable<String>('mapping_kind') == LocalEpgBinding.kind &&
          row.readNullable<int>('mapping_locked') == 0;
      if (alreadyMapped && !ours && !localFallback ||
          row.read<String>('name') != row.read<String>('catalog_name') ||
          row.readNullable<String>('tvg_id') !=
              row.readNullable<String>('catalog_epg_id') ||
          row.readNullable<String>('group_title') !=
              row.readNullable<String>('group_name')) {
        continue;
      }
      final metadata = jsonDecode(row.read<String>('metadata'));
      final id = row.read<String>('catalog_channel_id');
      final hash = row.read<String>('identity_hash');
      if (metadata is! Map ||
          !serverEpgMatchesRoute(
            metadata,
            id,
            hash,
            row.read<String>('local_channel_id'),
            row.read<String>('stream_url'),
          ) ||
          catalogEpgIdentityHash(metadata) != metadata['catalogIdentityHash'] ||
          metadata['confidence'] is! num ||
          !(metadata['confidence'] as num).isFinite ||
          (metadata['confidence'] as num) < .95 ||
          (metadata['confidence'] as num) > 1) {
        continue;
      }
      final localId = row.read<String>('local_channel_id');
      final localEpgId = row.read<String>('local_epg_channel_id');
      valid.add(localId);
      final old = previous[localId];
      final confidence = (metadata['confidence'] as num).toDouble();
      if (old?.epgChannelId == localEpgId && old?.confidence == confidence) {
        continue;
      }
      bindings.add(
        db.EpgMappingsCompanion.insert(
          channelId: localId,
          providerId: publicCatalogProviderId,
          epgChannelId: localEpgId,
          epgSourceId: serverEpgSourceId,
          confidence: Value(confidence),
          source: const Value('server'),
        ),
      );
    }
    for (final mapping in owned) {
      if (!valid.contains(mapping.channelId)) {
        await database.deleteMapping(mapping.channelId, mapping.providerId);
      }
    }
    await database.upsertMappings(bindings);
    await LocalEpgBinding(database).reconcile();
    return valid.length;
  });
}
