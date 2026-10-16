"""Persistent channel identities and conservative background route matching."""
import hashlib
import json
import re
import unicodedata
from pathlib import Path

RULES = json.loads(Path(__file__).with_name("channel_classification_rules.json").read_text(encoding="utf-8"))
COUNTRIES = {key.upper(): value for key, value in RULES["countries"].items()}
COUNTRIES["CN"] = "中国"
ROOTS = {"中国", "国际", "其他", "广播", "数字"}
ALIASES = {
    "beijingtv": "北京卫视", "beijingsatellite": "北京卫视", "btv1": "北京卫视",
    "北京卫视": "北京卫视", "hunantv": "湖南卫视", "hunansatellite": "湖南卫视",
    "湖南卫视": "湖南卫视", "zhejiangtv": "浙江卫视",
    "zhejiangsatellite": "浙江卫视", "浙江卫视": "浙江卫视",
    "bbc1": "bbcone", "bbcone": "bbcone", "bbc2": "bbctwo", "bbctwo": "bbctwo",
    "翡翠台": "翡翠台", "翡翠": "翡翠台", "tvbjade": "翡翠台",
}


def migrate(conn):
    # The caller owns commit/rollback; SQLite DDL participates in this transaction.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    if not conn.execute("SELECT 1 FROM catalog_migrations WHERE name='public_sources_v1'").fetchone():
        conn.execute("CREATE TABLE public_source_routes (source_id TEXT NOT NULL, digest TEXT NOT NULL, url TEXT NOT NULL, name TEXT NOT NULL, group_name TEXT NOT NULL, access TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(source_id,digest))")
        conn.execute("CREATE INDEX public_source_route_digest ON public_source_routes(digest)")
        conn.execute("CREATE TABLE public_source_refreshes (source_id TEXT PRIMARY KEY, attempted_at INTEGER NOT NULL, succeeded_at INTEGER, status TEXT NOT NULL, discovered INTEGER NOT NULL, retained INTEGER NOT NULL, skipped INTEGER NOT NULL)")
        conn.execute("INSERT INTO catalog_migrations VALUES ('public_sources_v1')")
    if not conn.execute("SELECT 1 FROM catalog_migrations WHERE name='channel_ai_v1'").fetchone():
        conn.execute("CREATE TABLE catalog_ai_decisions (digest TEXT PRIMARY KEY, signature TEXT NOT NULL, request_id TEXT NOT NULL, state TEXT NOT NULL, response TEXT, attempts INTEGER NOT NULL, attempted_at INTEGER NOT NULL, retry_at INTEGER NOT NULL, model TEXT NOT NULL, error_code TEXT)")
        conn.execute("CREATE INDEX catalog_ai_retry ON catalog_ai_decisions(state,retry_at)")
        conn.execute("INSERT INTO catalog_migrations VALUES ('channel_ai_v1')")
    if conn.execute("SELECT 1 FROM catalog_migrations WHERE name='channel_matching_v1'").fetchone():
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(routes)")}
    for name, definition in {"manual_name": "INTEGER NOT NULL DEFAULT 0", "merge_id": "TEXT",
                             "transferred": "INTEGER NOT NULL DEFAULT 0"}.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE routes ADD COLUMN {name} {definition}")
    conn.execute("CREATE TABLE catalog_channels (id TEXT PRIMARY KEY, metadata TEXT NOT NULL, group_name TEXT NOT NULL, profile TEXT NOT NULL)")
    conn.execute("CREATE TABLE catalog_channel_routes (digest TEXT PRIMARY KEY, channel_id TEXT, state TEXT NOT NULL, reason TEXT NOT NULL, signature TEXT NOT NULL)")
    conn.execute("CREATE INDEX catalog_channel_members ON catalog_channel_routes(channel_id)")
    conn.execute("INSERT INTO catalog_migrations VALUES ('channel_matching_v1')")


def clean_name(value):
    value = unicodedata.normalize("NFKC", value or "").strip()
    value = re.sub(r"\s*\[(?:Geo-blocked|Not 24/7)\]", "", value, flags=re.I)
    value = re.sub(r"\s*\((?:\d{3,4}p|HD|SD|FHD)\)", "", value, flags=re.I)
    value = re.sub(r"^(CCTV[\s_-]*\d{1,2}\+?)(?:HD|FHD|SD)$", r"\1", value, flags=re.I)
    return re.sub(r"(?:[\s_-]+|(?<=[\u3400-\u9fff]))(?:HD|FHD|SD|1080P|720P|高清|超清|标清)$", "", value, flags=re.I).strip()


def name_key(value):
    value = clean_name(value).casefold()
    central = re.match(r"^(?:cctv|央视|中央电视台)[\s_-]*0*(\d{1,2})(\+)?(?=$|[\s_.-]|[\u3400-\u9fff])", value)
    if central:
        quality = re.search(r"(?<![a-z0-9])([48]k)(?![a-z0-9])", value)
        return "cctv" + str(int(central[1])) + (central[2] or "") + (quality[1] if quality else "")
    value = re.sub(r"[\s_-]+", "", value)
    return ALIASES.get(value, value)


def valid_group(value):
    parts = value.split(" / ")
    if (parts[0] not in ROOTS or len(parts) > 8
            or any(not p.strip() or len(p) > 64 or any(ord(c) < 32 for c in p) for p in parts)):
        return "其他 / 待识别"
    return value


def _term(text, term):
    if re.fullmatch(r"[a-z]+", term):
        return re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", text, re.I) is not None
    return term.casefold() in text


def profile(name, epg=None, group="", country=None, region=None, trusted=False):
    display = clean_name(name)
    epg = unicodedata.normalize("NFKC", epg or "").strip().casefold()
    epg = re.sub(r"@(?:sd|hd|fhd)$", "", epg)
    qualified = re.fullmatch(r"(.+)\.([a-z]{2})(?:@(.+))?", epg)
    epg_country = qualified[2].upper() if qualified else None
    if epg_country == "UK": epg_country = "GB"
    if epg_country not in COUNTRIES: epg_country = None
    epg_key = name_key(qualified[1] if qualified else epg)
    key = name_key(display)
    identity = display.casefold() + " " + key
    province = None
    hits = [(len(term), p) for p, terms in RULES["provinces"].items()
            for term in terms if _term(identity, term)]
    if hits:
        province = max(hits)[1]
    inferred = "CN" if province or re.match(r"^(?:cctv|cgtn)", key) else "HK" if key == "翡翠台" else None
    declared = (country or "").upper() or None
    if trusted and not declared:
        parts = group.split(" / ")
        if parts[0] == "中国": declared = "CN"
        elif len(parts) > 1 and parts[0] == "国际":
            declared = next((code for code, label in COUNTRIES.items() if label == parts[1]), None)
    country = epg_country or inferred or declared
    conflict = bool(len({x for x in (epg_country, inferred, declared) if x}) > 1)
    variant_text = (display + " " + epg).casefold()
    variants = sorted(set(re.findall(r"(?<![a-z0-9])(?:[48]k|uhd)(?![a-z0-9])|\+\d+|\b(?:english|french|spanish|arabic|mandarin|cantonese)\b|英语|法语|西语|粤语|国语", variant_text)))
    if qualified and qualified[3] and qualified[3] not in ('4k', '8k', 'uhd'):
        variants.append('epg:' + qualified[3])
    # CCTV-5+ is the station identity; +1 remains a distinct time-shift feed.
    return {"name": key, "epg": epg_key, "country": country, "region": region or province,
            "variant": variants, "conflict": conflict, "qualified": bool(epg_country)}


def classify(row, p):
    if row["manual_category"]:
        return valid_group(row["group_name"])
    if p["country"] == "CN":
        if re.match(r"^(?:cctv|cgtn)", p["name"]): return "中国 / 央视"
        if p["region"] in RULES["provinces"]: return "中国 / " + p["region"]
        return "中国 / 未识别地区"
    if p["country"] in COUNTRIES:
        return "国际 / " + COUNTRIES[p["country"]]
    text = row["name"].casefold()
    if any(_term(text, t) for t in ("广播", "电台", "radio")): return "广播"
    if any(_term(text, t) for t in RULES["digital"]): return "数字"
    existing = valid_group(row["group_name"])
    return existing if existing.split(" / ")[0] != "其他" else "其他 / 待识别"


def _compatible(left, right):
    return (not left["conflict"] and not right["conflict"]
            and left["variant"] == right["variant"]
            and all(not left[k] or not right[k] or left[k] == right[k] for k in ("country", "region")))


def _signature(row):
    fields = ("name", "group_name", "epg_id", "manual_category", "manual_name", "merge_id", "transferred")
    return hashlib.sha256(json.dumps([row[f] for f in fields], ensure_ascii=False).encode()).hexdigest()


def _path(category_id, categories):
    parts = []
    while category_id:
        item = categories[category_id]
        parts.insert(0, item["name"])
        category_id = item["parentId"]
    return " / ".join(parts)


class Matcher:
    def __init__(self, conn, current):
        migrate(conn)
        self.conn = conn
        if current:
            categories = {c["id"]: c for c in current["categories"]}
            for channel in current["channels"]:
                group = _path(channel["categoryId"], categories)
                metadata = {k: v for k, v in channel.items() if k != "routes"}
                p = profile(channel["name"], channel["epgId"], group, channel["countryCode"], channel["regionCode"], True)
                conn.execute("INSERT OR IGNORE INTO catalog_channels VALUES (?,?,?,?)", (channel["id"], json.dumps(metadata, ensure_ascii=False), group, json.dumps(p)))
                for route in channel["routes"]:
                    digest = hashlib.sha256(route["url"].encode()).hexdigest()
                    conn.execute("INSERT OR IGNORE INTO catalog_channel_routes VALUES (?,?,'assigned','published','')", (digest, channel["id"]))
        self.entities = {r["id"]: {"metadata": json.loads(r["metadata"]), "group": r["group_name"], "profile": json.loads(r["profile"])} for r in conn.execute("SELECT * FROM catalog_channels ORDER BY id")}
        self.pending_ids = {r[0] for r in conn.execute("SELECT channel_id FROM catalog_channel_routes GROUP BY channel_id HAVING sum(state='assigned')=0")}
        self.names, self.epgs, self.merges = {}, {}, {}
        for identity, entity in self.entities.items():
            self._index(identity, entity["profile"])
            if entity["metadata"].get("mergeId"):
                self.merges[entity["metadata"]["mergeId"]] = identity
        self.assignments = {r["digest"]: dict(r) for r in conn.execute("SELECT * FROM catalog_channel_routes")}
        self.ai_decisions = {r["digest"]: dict(r) for r in conn.execute("SELECT digest,signature,response FROM catalog_ai_decisions WHERE state='accepted'")}
        # Previously accepted aliases are indexed only with the entity's scope.
        for row in conn.execute("SELECT r.*,m.channel_id,m.signature AS match_signature FROM routes r JOIN catalog_channel_routes m ON m.digest=r.digest WHERE m.state='assigned' AND r.blocked=0 AND r.deleted=0"):
            if row["match_signature"] not in ("", _signature(row)): continue
            entity = self.entities[row["channel_id"]]
            p = profile(row["name"], row["epg_id"])
            if _compatible(p, entity["profile"]): self._index(row["channel_id"], p)

    def _index(self, identity, p):
        if identity in self.pending_ids: return
        if p["name"]: self.names.setdefault(p["name"], set()).add(identity)
        if p["epg"]: self.epgs.setdefault(p["epg"], set()).add(identity)

    def _save_entity(self, identity, metadata, group, p):
        self.conn.execute("INSERT INTO catalog_channels VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET metadata=excluded.metadata,group_name=excluded.group_name,profile=excluded.profile", (identity, json.dumps(metadata, ensure_ascii=False), group, json.dumps(p)))
        self.entities[identity] = {"metadata": metadata, "group": group, "profile": p}
        self._index(identity, p)
        if metadata.get("mergeId"): self.merges[metadata["mergeId"]] = identity

    def resolve(self, row):
        signature = _signature(row)
        saved = self.assignments.get(row["digest"])
        p = profile(row["name"], row["epg_id"], row["group_name"], trusted=bool(row["manual_category"]))
        identity, reason = None, "insufficient-evidence"
        if row["merge_id"]:
            identity = self.merges.get(row["merge_id"])
            if identity is None:
                identity = "channel-" + hashlib.sha256((row["merge_id"] + "\n" + row["group_name"]).encode()).hexdigest()[:24]
            reason = "manual-merge"
        elif saved and saved["state"] == "assigned" and (saved["signature"] in ("", signature) or not row["transferred"]):
            previous = self.entities[saved["channel_id"]]
            if (saved["signature"] in ("", signature) or row["manual_name"]
                    or (p["name"] == previous["profile"]["name"] and _compatible(p, previous["profile"]))):
                identity, reason = saved["channel_id"], "existing-assignment"
        if identity is None and not p["conflict"]:
            named = {i for i in self.names.get(p["name"], set()) if _compatible(p, self.entities[i]["profile"])}
            epgs = {i for i in self.epgs.get(p["epg"], set()) if _compatible(p, self.entities[i]["profile"])} if p["epg"] else set()
            both = named & epgs
            choices = both if both else epgs if p["qualified"] else named
            if len(choices) == 1:
                candidate = next(iter(choices))
                target = self.entities[candidate]["profile"]
                conflict = p["epg"] and target["epg"] and p["epg"] != target["epg"]
                if conflict:
                    reason = "conflicting-epg"
                elif p["country"] or (both and p["epg"]):
                    identity, reason = candidate, "epg" if candidate in epgs else "name-alias"
            elif len(choices) > 1:
                reason = "ambiguous-match"
            elif p["country"] or row["manual_category"] or row["manual_name"]:
                identity = "channel-" + hashlib.sha256(json.dumps(["identity-v1", p], sort_keys=True).encode()).hexdigest()[:24]
                reason = "new-channel"
        if p["conflict"] and identity is None: reason = "conflicting-scope"
        if identity is None:
            decision = self.ai_decisions.get(row["digest"])
            if decision and decision["signature"] == signature and not any(row[k] for k in ("manual_name", "manual_category", "merge_id", "transferred")):
                from channel_ai_matching import accepted_identity
                accepted = accepted_identity(self, row, json.loads(decision["response"]))
                if accepted:
                    identity, p, group, display = accepted
                    if identity not in self.entities or identity in self.pending_ids:
                        previous = self.entities.get(identity)
                        metadata = dict(previous["metadata"]) if previous else dict(id=identity, categoryId="", sortOrder=len(self.entities), logoUrl=None)
                        metadata.update(name=display, epgId=row["epg_id"], countryCode=p["country"], regionCode=p["region"])
                        self.pending_ids.discard(identity)
                        self._save_entity(identity, metadata, group, p)
                    reason = "ai-match"
        unresolved = identity is None
        if unresolved:
            identity = "channel-" + hashlib.sha256(("pending-v1\n" + row["digest"]).encode()).hexdigest()[:24]
            self.pending_ids.add(identity)
        if identity:
            entity = self.entities.get(identity)
            group = classify(row, p)
            if entity:
                metadata = dict(entity["metadata"])
                if row["manual_category"]: entity["group"] = group
                if row["manual_name"]: metadata["name"] = row["name"]
                if not metadata["epgId"] and row["epg_id"]: metadata["epgId"] = row["epg_id"]
                if row["merge_id"]: metadata["mergeId"] = row["merge_id"]
                self._save_entity(identity, metadata, entity["group"], profile(metadata["name"], metadata["epgId"], entity["group"], metadata["countryCode"], metadata["regionCode"], True))
            else:
                name = row["name"] if row["manual_name"] else clean_name(row["name"])
                central = re.fullmatch(r"cctv(\d+)(\+)?([48]k)?", p["name"])
                if central and not row["manual_name"]:
                    name = "CCTV-" + central[1] + (central[2] or "") + (" " + central[3].upper() if central[3] else "")
                metadata = dict(id=identity, name=name, categoryId="", countryCode=p["country"], regionCode=p["region"], sortOrder=len(self.entities), epgId=row["epg_id"], logoUrl=None)
                if row["merge_id"]: metadata["mergeId"] = row["merge_id"]
                self._save_entity(identity, metadata, group, p)
            self._index(identity, p)
        state = "pending" if unresolved else "assigned"
        self.conn.execute("INSERT INTO catalog_channel_routes VALUES (?,?,?,?,?) ON CONFLICT(digest) DO UPDATE SET channel_id=excluded.channel_id,state=excluded.state,reason=excluded.reason,signature=excluded.signature", (row["digest"], identity, state, reason, signature))
        self.assignments[row["digest"]] = dict(channel_id=identity, state=state, reason=reason, signature=signature)
        return identity
