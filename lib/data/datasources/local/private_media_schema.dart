import 'package:drift/drift.dart';

/// Additive cache for existing v8 databases. Never included in channel inventory.
Future<void> ensurePrivateMediaSchema(GeneratedDatabase db) async {
  await db.customStatement('''CREATE TABLE IF NOT EXISTS private_media (
    provider_id TEXT NOT NULL, kind TEXT NOT NULL, source_id INTEGER NOT NULL,
    title TEXT NOT NULL, title_key TEXT NOT NULL, category TEXT NOT NULL,
    extension TEXT NOT NULL, tmdb_id INTEGER, year INTEGER,
    PRIMARY KEY(provider_id,kind,source_id))''');
  await db.customStatement(
    'CREATE INDEX IF NOT EXISTS private_title ON private_media(kind,title_key)',
  );
  await db.customStatement(
    'CREATE INDEX IF NOT EXISTS private_tmdb ON private_media(kind,tmdb_id)',
  );
  await db.customStatement('''CREATE TRIGGER IF NOT EXISTS private_media_remove
    AFTER DELETE ON providers BEGIN
    DELETE FROM private_media WHERE provider_id=OLD.id; END''');
  await db.customStatement('''CREATE TRIGGER IF NOT EXISTS private_media_rebind
    AFTER UPDATE ON providers WHEN NEW.url IS NOT OLD.url OR NEW.username IS NOT OLD.username
      OR NEW.password IS NOT OLD.password OR NEW.type IS NOT OLD.type
    BEGIN DELETE FROM private_media WHERE provider_id=OLD.id; END''');
}
