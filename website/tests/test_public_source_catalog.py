import gzip
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parents[1]))
import public_source_catalog as sources
from catalog_inventory import database, ingest, ingest_events
from process_channel_inventory import process
from publish_channel_catalog import validate


def playlist(*entries):
    return ("#EXTM3U\n" + "\n".join(entries) + "\n").encode()


def entry(name="Example TV", url="https://media.example.org/live.m3u8", attributes="", extras=""):
    attributes = " " + attributes if attributes else ""
    return f'#EXTINF:-1{attributes},{name}\n{extras}{url}'


def import_one(tmp_path, source="iptv-org", body=None):
    body = body or playlist(entry())
    candidates, discovered, skipped = sources.parse_playlist(body, sources.SOURCES[source])
    sources._store(sources.SOURCES[source], candidates, discovered, skipped, tmp_path, int(time.time()))
    return candidates


def client(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "DATA", tmp_path)
    app = FastAPI()
    app.include_router(sources.router)
    return TestClient(app)


def snapshot(tmp_path):
    manifest = json.loads((tmp_path / "channel-catalog/manifest.json").read_bytes())
    path = tmp_path / "channel-catalog/snapshots" / (manifest["sha256"] + ".json.gz")
    return json.loads(gzip.decompress(path.read_bytes()))


def test_all_sources_and_non_playlist_resource_types(tmp_path, monkeypatch):
    api = client(tmp_path, monkeypatch)
    response = api.get("/api/v1/channel-catalog/sources")
    assert response.status_code == 200
    data = response.json()
    assert {s["id"] for s in data["sources"]} == {"iptv-org", "free-tv", "vbskycn", "ccsh", "yuechan", "fanmingming", "yang-verified"}
    assert all(s["resourceType"] == "live-playlist" and s["rightsStatus"] == "unverified"
               and s["allowedCountries"] is None for s in data["sources"])
    assert {r["resourceType"] for r in data["resources"]} == {"player", "epg-tools", "channel-metadata"}
    assert json.loads(Path(__file__).parents[1].joinpath("sources.json").read_bytes()) == {"sources": []}


def test_source_route_exposes_automatic_existing_channel_assignment(tmp_path, monkeypatch):
    body = playlist(entry('CCTV-1', url='https://media.example.org/one.m3u8'))
    import_one(tmp_path, body=body)
    process(tmp_path, verifier=lambda _: True)
    identity = snapshot(tmp_path)['channels'][0]['id']
    body = playlist(entry('CCTV1HD', url='https://media.example.org/two.m3u8'))
    import_one(tmp_path, 'free-tv', body)
    process(tmp_path, verifier=lambda _: True)
    response = client(tmp_path, monkeypatch).get('/api/v1/channel-catalog/source-routes?sourceId=free-tv')
    item = response.json()['routes'][0]
    assert item['channelId'] == identity
    assert item['matching']['state'] == 'assigned'
    assert item['verification']['state'] == 'server-verified'


def test_migration_is_idempotent_and_preserves_existing_routes(tmp_path):
    ingest([dict(name="Original", url="https://media.example.org/old.m3u8", group="其他", source="old", blocked=True)], "a" * 64, tmp_path)
    with database(tmp_path) as conn:
        conn.execute("DROP TABLE public_source_routes")
        conn.execute("DROP TABLE public_source_refreshes")
        conn.execute("DELETE FROM catalog_migrations WHERE name='public_sources_v1'")
    for _ in range(2):
        with database(tmp_path) as conn:
            assert conn.execute("SELECT count(*) FROM catalog_migrations WHERE name='public_sources_v1'").fetchone()[0] == 1
            assert conn.execute("SELECT blocked FROM routes").fetchone()[0] == 1
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_geo_labels_do_not_turn_channel_country_into_allowlist(tmp_path, monkeypatch):
    body = playlist(entry("Example [Geo-blocked] [Not 24/7]", attributes='tvg-country="CN" group-title="News"'))
    imported = import_one(tmp_path, body=body)
    assert imported[0]["name"] == "Example"
    access = imported[0]["access"]
    assert access["geoStatus"] == "restricted"
    assert access["allowedCountries"] is None
    assert access["availability"] == "not-24-7"
    items = client(tmp_path, monkeypatch).get("/api/v1/channel-catalog/source-routes?sourceId=iptv-org").json()["routes"]
    assert items[0]["verification"]["state"] == "candidate"
    assert items[0]["verification"]["scope"] == "catalog-server"


def test_category_limits_cannot_poison_snapshot_publication(tmp_path):
    body = playlist(entry(), entry("Oversized group", url="https://media.example.org/long.m3u8",
                                 attributes='group-title="' + 'a' * 65 + '"'))
    candidates = import_one(tmp_path, body=body)
    assert len(candidates) == 1
    assert process(tmp_path, verifier=lambda _: True)["published"]
    validate(snapshot(tmp_path))


def test_source_migration_rolls_back_ddl_and_retries(tmp_path, monkeypatch):
    import sqlite3
    import catalog_inventory
    with database(tmp_path) as conn:
        conn.execute("DROP TABLE public_source_routes")
        conn.execute("DROP TABLE public_source_refreshes")
        conn.execute("DELETE FROM catalog_migrations WHERE name='public_sources_v1'")
    migrate = catalog_inventory._migrate_public_sources
    def interrupted(conn):
        migrate(conn)
        raise RuntimeError("interrupted")
    monkeypatch.setattr(catalog_inventory, "_migrate_public_sources", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        with database(tmp_path):
            pass
    with sqlite3.connect(tmp_path / "channel_inventory.sqlite3") as conn:
        assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'public_source_%'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM catalog_migrations WHERE name='public_sources_v1'").fetchone()[0] == 0
    monkeypatch.setattr(catalog_inventory, "_migrate_public_sources", migrate)
    with database(tmp_path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_concurrent_startup_runs_source_migration_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    with database(tmp_path) as conn:
        conn.execute("DROP TABLE public_source_routes")
        conn.execute("DROP TABLE public_source_refreshes")
        conn.execute("DELETE FROM catalog_migrations WHERE name='public_sources_v1'")
    def reopen(_):
        with database(tmp_path) as conn:
            return conn.execute("SELECT count(*) FROM catalog_migrations WHERE name='public_sources_v1'").fetchone()[0]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(reopen, range(8))) == [1] * 8


def test_multicast_retained_without_http_probing_or_publication(tmp_path, monkeypatch):
    import_one(tmp_path, "yuechan", playlist(entry("CCTV1", "rtp://239.76.0.1:1234")))
    calls = []
    assert not process(tmp_path, verifier=lambda url: calls.append(url))["published"]
    assert calls == []
    with database(tmp_path) as conn:
        assert conn.execute("SELECT count(*) FROM routes").fetchone()[0] == 0
    item = client(tmp_path, monkeypatch).get("/api/v1/channel-catalog/source-routes?sourceId=yuechan").json()["routes"][0]
    assert item["access"]["network"] == "operator-multicast"
    assert item["verification"]["state"] == "network-required"


def test_ipv6_failure_is_retained_and_later_success_can_publish(tmp_path, monkeypatch):
    import_one(tmp_path, "fanmingming", playlist(entry(url="https://[2606:4700:4700::1111]/live.m3u8")))
    assert not process(tmp_path, verifier=lambda _: False)["published"]
    api = client(tmp_path, monkeypatch)
    item = api.get("/api/v1/channel-catalog/source-routes?sourceId=fanmingming").json()["routes"][0]
    assert item["access"]["network"] == "ipv6"
    assert item["verification"]["state"] == "server-unverified"
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET checked_at=0")
        assert conn.execute("SELECT blocked,deleted FROM routes").fetchone()[:] == (0, 0)
    assert process(tmp_path, verifier=lambda _: True)["published"]
    route = snapshot(tmp_path)["channels"][0]["routes"][0]
    assert route["origins"][0]["access"]["network"] == "ipv6"
    validate(snapshot(tmp_path))


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/live", "http://10.0.0.1/live", "http://[::1]/live",
    "https://media.example.org/live?token=private-value",
    "https://media.example.org/live?wsSecret=private-value",
    "https://media.example.org/live?sign=private-value",
    "https://media.example.org/live?key=private-value",
    "https://media.example.org/live?sig=private-value",
    "https://user:private-value@media.example.org/live",
    "https://media.example.org/live/user/private-value/one.ts",
    "https://media.example.org/live|Cookie=private-value",
    "rtsp://media.example.org/live", "rtp://127.0.0.1:1234",
    "rtp://239.76.0.1:1234?auth=private-value", "file:///tmp/live",
    "https://media.example.org/watch.html",
])
def test_unsafe_or_unsupported_routes_never_persist(tmp_path, url, caplog):
    import_one(tmp_path, body=playlist(entry(), entry("Unsafe", url)))
    with database(tmp_path) as conn:
        assert conn.execute("SELECT count(*) FROM public_source_routes").fetchone()[0] == 1
        assert "private-value" not in str([tuple(r) for r in conn.execute("SELECT * FROM routes")])
    assert "private-value" not in caplog.text


def test_drm_and_custom_headers_are_skipped_without_storing_options(tmp_path):
    candidates, _, skipped = sources.parse_playlist(playlist(entry(),
        entry("DRM", extras="#KODIPROP:inputstream.adaptive.license_key=private-value\n"),
        entry("Header", extras="#EXTVLCOPT:http-referrer=https://private-value\n")), sources.SOURCES["iptv-org"])
    assert len(candidates) == 1 and skipped == 2


@pytest.mark.parametrize("kind", ["delete", "retire"])
def test_route_dedup_and_manual_classification_and_tombstones(tmp_path, monkeypatch, kind):
    body = playlist(entry("CCTV1", "HTTPS://MEDIA.EXAMPLE.ORG:443/live.m3u8"))
    imported = import_one(tmp_path, body=body)
    import_one(tmp_path, "free-tv", body)
    digest = imported[0]["digest"]
    with database(tmp_path) as conn:
        assert conn.execute("SELECT count(*) FROM routes").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM route_origins").fetchone()[0] == 2
        conn.execute("UPDATE routes SET group_name='中国 / 地方',manual_category=1")
    import_one(tmp_path, body=body)
    assert process(tmp_path, verifier=lambda _: True)["published"]
    payload = snapshot(tmp_path)
    assert len(payload["channels"][0]["routes"][0]["origins"]) == 2
    with database(tmp_path) as conn:
        assert conn.execute("SELECT group_name FROM routes WHERE digest=?", (digest,)).fetchone()[0] == "中国 / 地方"
    url = imported[0]["url"]
    ingest_events([dict(id="d" * 32, kind=kind, url=url)], "a" * 64, tmp_path)
    import_one(tmp_path, body=body)
    process(tmp_path, limit=0)
    assert snapshot(tmp_path)["channels"] == []
    assert client(tmp_path, monkeypatch).get("/api/v1/channel-catalog/source-routes?sourceId=iptv-org").json()["routes"] == []


@pytest.mark.parametrize("kind", ["delete", "retire"])
def test_replacement_merges_without_restoring_retired_route(tmp_path, monkeypatch, kind):
    old_url = "https://media.example.org/live.m3u8"
    new_url = "https://media.example.org/replacement.m3u8"
    old = import_one(tmp_path, body=playlist(entry("CCTV-1", old_url)))[0]
    process(tmp_path, verifier=lambda _: True)
    identity = snapshot(tmp_path)["channels"][0]["id"]
    ingest_events([dict(id="e" * 32, kind=kind, url=old_url)], "a" * 64, tmp_path)
    process(tmp_path, limit=0)
    assert snapshot(tmp_path)["channels"] == []
    for _ in range(2):
        import_one(tmp_path, "free-tv", playlist(
            entry("CCTV1HD", "HTTPS://MEDIA.EXAMPLE.ORG:443/live.m3u8"),
            entry("CCTV1HD", new_url)))
        probed = []
        process(tmp_path, verifier=lambda url: probed.append(url) or True)
        assert old_url not in probed
        channels = snapshot(tmp_path)["channels"]
        assert len(channels) == 1
        assert channels[0]["id"] == identity
        assert [r["url"] for r in channels[0]["routes"]] == [new_url]
        api = client(tmp_path, monkeypatch)
        items = api.get("/api/v1/channel-catalog/source-routes?sourceId=free-tv").json()["routes"]
        assert [r["url"] for r in items] == [new_url]
        assert items[0]["channelId"] == identity
        exported = api.get("/api/v1/channel-catalog/source-playlists/free-tv.m3u").text
        assert new_url in exported
        assert old_url not in exported
        with database(tmp_path) as conn:
            row = conn.execute("SELECT blocked,deleted FROM routes WHERE digest=?", (old["digest"],)).fetchone()
            assert tuple(row) == ((1, 0) if kind == "retire" else (0, 1))


def test_refresh_atomic_failure_scheduling_and_no_secret_error_text(tmp_path, monkeypatch):
    only = {"iptv-org": sources.SOURCES["iptv-org"]}
    monkeypatch.setattr(sources, "SOURCES", only)
    assert sources.refresh(tmp_path, fetcher=lambda _: playlist(entry()))["sources"][0]["status"] == "ok"
    assert sources.refresh(tmp_path, fetcher=lambda _: pytest.fail("must not fetch"))["sources"][0]["status"] == "not-due"
    assert sources.refresh(tmp_path, fetcher=lambda _: b"<html>error private-value</html>", force=True)["sources"][0]["status"] == "failed"
    assert sources.refresh(tmp_path, fetcher=lambda _: playlist(entry(), '#EXTINF:-1,Truncated'), force=True)["sources"][0]["status"] == "failed"
    with database(tmp_path) as conn:
        assert conn.execute("SELECT count(*) FROM public_source_routes WHERE active=1").fetchone()[0] == 1
        state = dict(conn.execute("SELECT * FROM public_source_refreshes").fetchone())
        assert state["succeeded_at"] and state["retained"] == 1
        assert "private-value" not in json.dumps(state)


def test_pagination_filters_deleted_rows_before_limit_and_validates_query(tmp_path, monkeypatch):
    import_one(tmp_path, body=playlist(*(entry(f"TV{i}", f"https://media.example.org/{i}.m3u8") for i in range(5))))
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET deleted=1 WHERE digest=(SELECT min(digest) FROM routes)")
    api = client(tmp_path, monkeypatch)
    query = "/api/v1/channel-catalog/source-routes?sourceId=iptv-org&limit=2"
    first = api.get(query).json()
    second = api.get(query + "&after=" + first["nextCursor"]).json()
    assert len(first["routes"]) == len(second["routes"]) == 2
    assert len({r["id"] for r in first["routes"] + second["routes"]}) == 4
    assert second["nextCursor"] is None
    assert api.get(query + "&after=invalid").status_code == 422
    assert api.get("/api/v1/channel-catalog/source-routes?sourceId=missing").status_code == 404
    assert api.get(query.replace("limit=2", "limit=201")).status_code == 422


def test_removed_upstream_candidates_keep_historical_snapshot_provenance(tmp_path, monkeypatch):
    import_one(tmp_path, body=playlist(entry("Old [Geo-blocked]")))
    process(tmp_path, verifier=lambda _: True)
    import_one(tmp_path, body=playlist(entry("New", "https://media.example.org/new.m3u8")))
    process(tmp_path, limit=0)
    old_route = snapshot(tmp_path)["channels"][0]["routes"][0]
    assert old_route["origins"][0]["access"]["geoStatus"] == "restricted"
    candidates = client(tmp_path, monkeypatch).get("/api/v1/channel-catalog/source-routes?sourceId=iptv-org").json()["routes"]
    assert [r["name"] for r in candidates] == ["New"]


def test_snapshot_rejects_invented_allowlists_and_multicast(tmp_path):
    import_one(tmp_path)
    process(tmp_path, verifier=lambda _: True)
    payload = snapshot(tmp_path)
    access = payload["channels"][0]["routes"][0]["origins"][0]["access"]
    access["allowedCountries"] = ["CN"]
    with pytest.raises(ValueError, match="allowlist"):
        validate(payload)
    access["allowedCountries"] = None
    access["network"] = "operator-multicast"
    with pytest.raises(ValueError, match="discovery-only"):
        validate(payload)


def test_byte_entry_limits_and_header_validation(monkeypatch):
    with pytest.raises(ValueError):
        sources.parse_playlist(b"x" * (sources.MAX_BYTES + 1), sources.SOURCES["iptv-org"])
    monkeypatch.setattr(sources, "MAX_ENTRIES", 1)
    with pytest.raises(ValueError):
        sources.parse_playlist(playlist(entry(), entry()), sources.SOURCES["iptv-org"])
    with pytest.raises(ValueError):
        sources.parse_playlist(b"#EXTM3U\n", sources.SOURCES["iptv-org"])


def test_fetch_reuses_public_address_and_redirect_guards(monkeypatch):
    import process_channel_inventory as worker
    checked = []
    monkeypatch.setattr(worker, "_public_target", checked.append)
    class Response:
        status = 200
        headers = {"Content-Length": str(sources.MAX_BYTES + 1)}
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def read(self, *_): pytest.fail("oversized body must not be read")
    handlers = []
    def opener(*items):
        handlers.extend(items)
        return SimpleNamespace(open=lambda *_args, **_kwargs: Response())
    monkeypatch.setattr(sources.urllib.request, "build_opener", opener)
    with pytest.raises(ValueError, match="Oversized"):
        sources.fetch_playlist("https://media.example.org/list.m3u")
    assert checked == ["https://media.example.org/list.m3u"]
    assert any(isinstance(h, worker._Redirect) for h in handlers)
    assert any(isinstance(h, worker._HTTPSHandler) for h in handlers)


def test_subscription_export_works_with_standard_parser_and_restriction_labels(tmp_path, monkeypatch):
    from ipytv import playlist as m3u
    body = playlist(entry("Regional [Geo-blocked] [Not 24/7]", attributes='tvg-id="regional"'),
                    entry("IPv6 TV", "https://[2606:4700:4700::1111]/live.m3u8"))
    import_one(tmp_path, body=body)
    api = client(tmp_path, monkeypatch)
    response = api.get("/api/v1/channel-catalog/source-playlists/iptv-org.m3u")
    assert response.status_code == 200
    parsed = m3u.loads(response.text)
    assert len(parsed) == 2
    assert {c.name for c in parsed} == {"Regional [Geo-blocked] [Not 24/7]", "IPv6 TV [IPv6]"}
    assert next(c for c in parsed if c.name.startswith("Regional")).attributes["tvg-id"] == "regional"
    assert len({c.attributes["bobtv-route-id"] for c in parsed}) == 2
    with database(tmp_path) as conn:
        conn.execute("UPDATE routes SET blocked=1")
    assert api.get("/api/v1/channel-catalog/source-playlists/iptv-org.m3u").text == "#EXTM3U\n"
    assert api.get("/api/v1/channel-catalog/source-playlists/missing.m3u").status_code == 404


def test_subscription_keeps_multi_route_epg_and_comma_names(tmp_path, monkeypatch):
    from ipytv import playlist as m3u
    body = playlist(entry('Arts, Culture', attributes='tvg-id="arts" group-title="Movies"'),
                    entry('Arts, Culture', url='https://media.example.org/backup.m3u8',
                          attributes='tvg-id="arts" group-title="Movies"'))
    import_one(tmp_path, body=body)
    response = client(tmp_path, monkeypatch).get("/api/v1/channel-catalog/source-playlists/iptv-org.m3u")
    parsed = m3u.loads(response.text)
    assert len(parsed) == 2
    assert {c.name for c in parsed} == {"Arts, Culture"}
    assert {c.attributes["tvg-id"] for c in parsed} == {"arts"}
    assert len({c.attributes["bobtv-route-id"] for c in parsed}) == 2


def test_failed_batch_advances_queue_without_global_retirement(tmp_path):
    body = playlist(*(entry(f"TV{i}", f"https://media.example.org/{i}.m3u8") for i in range(10)))
    import_one(tmp_path, body=body)
    calls = []
    def fail(url):
        calls.append(url)
        return False
    process(tmp_path, limit=8, verifier=fail)
    first = set(calls)
    calls.clear()
    process(tmp_path, limit=8, verifier=fail)
    assert len(first) == 8 and len(calls) == 2 and not first.intersection(calls)
    with database(tmp_path) as conn:
        assert conn.execute("SELECT count(*) FROM routes WHERE blocked=1 OR deleted=1").fetchone()[0] == 0
        assert conn.execute("SELECT sum(failures) FROM routes").fetchone()[0] == 2


def test_private_dns_and_redirect_targets_are_not_fetched(monkeypatch):
    import process_channel_inventory as worker
    monkeypatch.setattr(worker.socket, "getaddrinfo", lambda *_a, **_kw: [(2, 1, 6, "", ("10.0.0.1", 443))])
    with pytest.raises(ValueError, match="Non-public"):
        sources.fetch_playlist("https://media.example.org/list.m3u")
    request = sources.urllib.request.Request("https://media.example.org/list.m3u")
    with pytest.raises(ValueError):
        worker._Redirect().redirect_request(request, None, 302, "", {}, "http://127.0.0.1/live")


def test_real_http_subscription_and_verified_snapshot(tmp_path, monkeypatch):
    import socket
    import threading
    import httpx
    import uvicorn
    import channel_catalog
    import source_registry
    import app as website
    import_one(tmp_path, body=playlist(entry("Regional [Geo-blocked]")))
    process(tmp_path, verifier=lambda _: True)
    monkeypatch.setattr(sources, "DATA", tmp_path)
    monkeypatch.setattr(channel_catalog, "DATA", tmp_path)
    monkeypatch.setattr(source_registry, "DATA", tmp_path)
    source_registry.migrate(tmp_path / source_registry.REPORT_DB)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    server = uvicorn.Server(uvicorn.Config(website.app, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        assert server.started
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        with httpx.Client(base_url=base, trust_env=False, timeout=5) as http:
            upstreams = http.get("/api/v1/channel-catalog/sources").json()["sources"]
            subscription = http.get(upstreams[0]["subscriptionUrl"])
            assert "[Geo-blocked]" in subscription.text
            routes = http.get("/api/v1/channel-catalog/source-routes?sourceId=iptv-org").json()["routes"]
            assert routes[0]["verification"]["state"] == "server-verified"
            manifest = http.get("/api/v1/channel-catalog/manifest").json()
            compressed = http.get(manifest["snapshotUrl"]).content
            assert len(compressed) == manifest["compressedBytes"]
            import hashlib
            assert hashlib.sha256(compressed).hexdigest() == manifest["sha256"]
            assert json.loads(gzip.decompress(compressed))["channels"][0]["routes"][0]["origins"]
            assert http.get("/api/v1/sources").json() == {"sources": []}
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()
