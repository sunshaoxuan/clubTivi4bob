"""What the public guides call each station, and which guides there are.

Once a day this reads the open iptv-org channel database and the lists in which guide
publishers name their files. The result is one local file:

  names    every spelling known for a channel ID, reduced by loose_key
  direct   for some guides, which of their own IDs is which channel ID
  sources  guides found in the publishers' lists

epg_public_guides reads that file, so a guide, spelling or ID added upstream is tried
without a change here. When a list cannot be read, what was known before stays.
"""
import argparse
from collections import defaultdict
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata

from catalog_inventory import DATA
from epg_ingest import EpgError

HOUR = 3600
FILE = 'guide-index.json'
CHANNELS = 'https://iptv-org.github.io/api/channels.json'
GUIDES = 'https://iptv-org.github.io/api/guides.json'
OPENEPG = 'https://www.open-epg.com/app/guides.php'
EPGSHARE = 'https://epgshare01.online/epgshare01/'
MJH = 'https://raw.githubusercontent.com/matthuisman/i.mjh.nz/master/'
GREATER_CHINA = ('CN', 'HK', 'MO', 'TW')
# The same name carries another schedule in each state or city of Australia. The
# general guide for Vietnam is 13 hours off and over by the time it is corrected.
LEFT_OUT = {'AU1', 'VN1', 'australia'}
# open-epg names its files by country.
COUNTRIES = dict(pair.split(':') for pair in '''albania:AL argentina:AR austria:AT barbados:BB belgium:BE bolivia:BO
    bosnia:BA brazil:BR bulgaria:BG canada:CA chile:CL china:CN colombia:CO costarica:CR croatia:HR cyprus:CY czech:CZ
    denmark:DK dominican:DO ecuador:EC egypt:EG elsalvador:SV estonia:EE finland:FI france:FR georgia:GE germany:DE
    ghana:GH greece:GR guatemala:GT honduras:HN hongkong:HK hungary:HU iceland:IS india:IN indonesia:ID ireland:IE
    israel:IL italy:IT ivorycoast:CI jamaica:JM japan:JP kenya:KE korea:KR latvia:LV lithuania:LT luxembourg:LU macau:MO
    macedonia:MK madagascar:MG malawi:MW malaysia:MY malta:MT mauritius:MU mexico:MX moldova:MD mongolia:MN montenegro:ME
    morocco:MA mozambique:MZ namibia:NA netherlands:NL newzealand:NZ nigeria:NG norway:NO pakistan:PK palestine:PS
    panama:PA paraguay:PY peru:PE philippines:PH poland:PL portugal:PT puertorico:PR qatar:QA reunion:RE romania:RO
    russia:RU saudiarabia:SA senegal:SN serbia:RS singapore:SG slovakia:SK slovenia:SI southafrica:ZA spain:ES sweden:SE
    switzerland:CH taiwan:TW tanzania:TZ thailand:TH trinidad:TT turkey:TR uae:AE uganda:UG ukraine:UA unitedkingdom:GB
    unitedstates:US uruguay:UY uzbekistan:UZ venezuela:VE vietnam:VN zambia:ZM zimbabwe:ZW'''.split())
# Where no second guide exists, a newscast with a fixed hour proves the clock:
# the guide's station ID, title, time zone and local hour.
ANCHORS = {
    'albania': ['KlanKosova.al', '^Lajme 12', 'Europe/Tirane', '12:00'],
    'belgium': ['RTLtvi.be', '^RTL INFO 19', 'Europe/Brussels', '19:00'],
    'estonia': ['ETV.ee', '^Aktuaalne kaamera', 'Europe/Tallinn', '21:00'],
    'georgia': ['Rustavi2.ge', '^კურიერი', 'Asia/Tbilisi', '18:00'],
    'vietnam': ['HTV7.vn', '60 giây', 'Asia/Ho_Chi_Minh', '18:30']}
# Free streaming services run their own schedule under a name shared with others.
PLATFORMS = ('Plex', 'PlutoTV', 'Roku', 'SamsungTVPlus')
# Other sites whose station IDs iptv-org maps, and that some guide here uses.
MAPPED = {'airtelxstream.in', 'dishtv.in', 'gatotv.com', 'mytvsuper.com', 'sundirectgo.in', 'webtv.delta.nl', 'zee5.com'}

SIMPLIFIED = str.maketrans(
    '亞來價優別創劇動喬國報場娛宮岡島嶺庫愛慶戲時會東極樂歐歡沖溫濟灣災為無環畫盤競節粵絡經綜綫網線聞艷華葉藝蘭蝦衛衝製見視覽訊語調謡譜財賀資質購輪農週遊運選釣釧銀鏡長門開間陽際電韓頃項'
    '頻館馬驚體鳥鳳麗黃兒學術車證點臺親龍貴龜書數雲廣鐵煙勝興義總醫養餘連過還這裡後對從發業麼專員議聯賽當靈靜風飛雞鴨魚鹽麥齊蘇寧圖隊陸陰隨險雜離難須顧顯類飯騎驗鬥黨齡樣機權橋檔歸殺氣決'
    '況涼減湯溝準滅漢潔澤濱濰煉熱牽狀獨獎產療盡監',
    '亚来价优别创剧动乔国报场娱宫冈岛岭库爱庆戏时会东极乐欧欢冲温济湾灾为无环画盘竞节粤络经综线网线闻艳华叶艺兰虾卫冲制见视览讯语调谣谱财贺资质购轮农周游运选钓钏银镜长门开间阳际电韩顷项'
    '频馆马惊体鸟凤丽黄儿学术车证点台亲龙贵龟书数云广铁烟胜兴义总医养余连过还这里后对从发业么专员议联赛当灵静风飞鸡鸭鱼盐麦齐苏宁图队陆阴随险杂离难须顾显类饭骑验斗党龄样机权桥档归杀气决'
    '况凉减汤沟准灭汉洁泽滨潍炼热牵状独奖产疗尽监') | str.maketrans(
    '費紀實識異處記錄瀾峽區裝測試緯強鉅獻',
    '费纪实识异处记录澜峡区装测试纬强巨献')
TAGS = re.compile(r'^\s*\[[^\]]*\]\s*|\s*\[(?:not 24/7|geo-blocked)\]', re.I)
# A country or picture size in brackets says where a card was found, not which station it is.
PLACES = re.compile(r'''\s*\((?:argentina|australia|bolivia|brazil|canada|chile|colombia|costa\ rica|ecuador|el\ salvador
    |france|germany|guatemala|honduras|india|ital(?:y|ia)|latin\ america|latinoam[eé]rica|m[eé]xico|nicaragua|panam[aá]
    |paraguay|per[uú]|poland|rep[uú]blica\ dominicana|romania|spain|turkey|united\ (?:kingdom|states)|uk|uruguay|usa
    |venezuela|\d{3,4}[ip])\)''', re.I | re.X)


def name_key(value, label=False):
    """Spelling only: case, width, spaces, and (unless label is set) a trailing picture-quality label."""
    value = unicodedata.normalize('NFKC', value or '').strip().casefold()
    if not label:
        value = re.sub(r'(?:[\s\[(]+(?:hd|sd|fhd|uhd|4k|1080p|720p)[\])]*|高清|标清|超清)$', '', value)
    return re.sub(r'[\s_-]+', '', value)


def loose_key(value, label=False):
    """name_key, also without accents, punctuation, bracketed places and Chinese script variants.

    Numbers, time shifts such as "+1", and every other word still count.
    """
    value = PLACES.sub('', TAGS.sub('', value or '')).translate(SIMPLIFIED)
    if re.search('[A-Za-z]', value):
        # Accents are only dropped from Latin letters; in other scripts the marks are letters.
        value = ''.join(c if ord(c) > 0x24f and not 0x1e00 <= ord(c) < 0x1f00 else
            ''.join(d for d in unicodedata.normalize('NFKD', c) if not unicodedata.combining(d)) for c in value)
    key = re.sub(r"[.'`’:,!&/|]", '', name_key(name_key(value, label), label))
    # Guides and cards differ in whether they say "station" after a full Chinese name.
    return key if label else re.sub(r'(?<=[\u4e00-\u9fff]{4})(?:台|频道)$', '', key)


def scope(country):
    """Stations of Greater China appear in each other's guides under one name."""
    return 'CN' if country in GREATER_CHINA else country


def country_of(identity):
    code = identity.rsplit('.', 1)[-1].upper()
    return 'GB' if code == 'UK' else code


def source(name, url, page, countries, refresh, **options):
    return {'id': 'public-guide-' + name.replace('_', '-'), 'url': url, 'format': 'public-guide-xmltv', 'evidenceUrl': page,
            'countries': list(countries), 'refreshSeconds': refresh, **options}


def open_epg(page):
    """One file per country, to be read once a day as the publisher asks."""
    found = {}
    for name in sorted(set(re.findall(r'open-epg\.com/files/([a-z]+)\.xml\.gz', page)) - LEFT_OUT):
        if country := COUNTRIES.get(name):
            found[name] = source('openepg-' + name, f'https://www.open-epg.com/files/{name}.xml.gz',
                'https://www.open-epg.com/app/guides.php', GREATER_CHINA if country in GREATER_CHINA else (country,),
                24 * HOUR, second=True, suffix=True, **({'anchor': ANCHORS[name]} if name in ANCHORS else {}))
    return list(found.values())


def epgshare(page):
    found = []
    for name in sorted(set(re.findall(r'epg_ripper_([A-Z]{2}(?:\d|_SPORTS1))\.xml\.gz', page)) - LEFT_OUT):
        country = {'UK': 'GB'}.get(name[:2], name[:2])
        found.append(source('epgshare-' + name.lower(), f'{EPGSHARE}epg_ripper_{name}.xml.gz', EPGSHARE,
            GREATER_CHINA if country in GREATER_CHINA else (country,), 12 * HOUR))
    return found


def mjh(paths):
    """These are matched by ID only, so a regional feed cannot stand in for another."""
    return [source('mjh-' + re.sub(r'[^a-z0-9]+', '-', path.lower()), MJH + path + '.xml.gz', 'https://i.mjh.nz/',
            (), 8 * HOUR, direct=path, **({'platform': path.split('/')[0]} if path.split('/')[0] in PLATFORMS else {}))
        for path in sorted(paths) if re.fullmatch(r'[A-Za-z0-9_]+(?:/[A-Za-z0-9_]+){1,2}', path)]


def build(channels, guides):
    """Names and direct IDs from the two iptv-org lists."""
    names, direct, exact = defaultdict(set), defaultdict(dict), defaultdict(set)

    def add(identity, name):
        names[identity].add(loose_key(name))
        exact[scope(country_of(identity)), loose_key(name, label=True)].add(identity)
    for channel in channels:
        for name in (channel['name'], *(channel.get('alt_names') or ())):
            add(channel['id'], name)
    for guide in guides:
        identity = guide.get('channel')
        if identity not in names:
            continue
        add(identity, guide.get('site_name'))
        if guide['site'] == 'i.mjh.nz':
            path, _, own = guide['site_id'].partition('#')
        elif guide['site'] == 'epg.iptvx.one':
            path, own = 'iptvx', guide['site_id']
        elif guide['site'] in MAPPED:
            path, own = guide['site'], guide['site_id']
        else:
            continue
        if path and own:
            direct[path][own] = [identity, guide.get('feed') or '']
    # "Travel Mix 4K" does not own "Travel Mix" when a station of that very name exists.
    names = {i: sorted(k for k in keys if k and (i in (own := exact.get((scope(country_of(i)), k), ())) or not own))
             for i, keys in names.items()}
    # A card may still carry the ID a station had before it was renamed.
    renamed = {c['id']: new for c in channels if (new := (c.get('replaced_by') or '').partition('@')[0]) in names}
    for old in renamed:
        del names[old]
    return names, dict(direct), renamed


def load(directory):
    try:
        value = json.loads((Path(directory) / FILE).read_text(encoding='utf8'))
        return value if isinstance(value.get('names'), dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def run(root=DATA, *, now=None, fetcher=None):
    now = int(time.time()) if now is None else now
    if fetcher is None:
        from epg_public_guides import fetch as fetcher
    directory = Path(root) / 'epg'
    directory.mkdir(parents=True, exist_ok=True)

    def read(url):
        with tempfile.TemporaryFile() as body:
            fetcher({'url': url}, body)
            body.seek(0)
            return body.read()

    with (directory / 'guide-index.lock').open('a') as owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'stage': 'guide_index', 'state': 'already_running'}
        old = load(directory)
        names, direct, renamed, errors = old.get('names', {}), old.get('direct', {}), old.get('renamed', {}), []
        lists = old.get('lists', {})
        try:
            fresh, ids, moved = build(json.loads(read(CHANNELS)), json.loads(read(GUIDES)))
            if len(fresh) < len(names) * 0.8 or not ids:
                raise ValueError('short list')
            names, direct, renamed = fresh, ids, moved
            lists = {**lists, 'mjh': mjh(p for p in ids if p != 'iptvx' and p not in MAPPED)}
        except (EpgError, OSError, ValueError, TypeError, KeyError):
            errors.append('iptv-org')
        for name, url, parse in (('openepg', OPENEPG, open_epg), ('epgshare', EPGSHARE, epgshare)):
            try:
                found = parse(read(url).decode('utf8', 'replace'))
                if len(found) < len(lists.get(name, ())) / 2 or not found:
                    raise ValueError('short list')
                lists = {**lists, name: found}
            except (EpgError, OSError, ValueError):
                errors.append(name)
        before = {s['id'] for group in old.get('lists', {}).values() for s in group}
        after = {s['id'] for group in lists.values() for s in group}
        value = {'builtAt': now, 'names': names, 'direct': direct, 'renamed': renamed, 'lists': lists}
        pending = directory / ('.' + FILE + '.new')
        pending.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')), encoding='utf8')
        os.replace(pending, directory / FILE)
    return {'stage': 'guide_index', 'state': 'partial' if errors else 'updated', 'checkedAtUtc': now, 'errors': errors,
            'guides': len(after), 'newGuides': len(after - before), 'newGuideIds': sorted(after - before)[:20],
            'knownChannels': len(names), 'newNames': sum(len(set(keys) - set(old.get('names', {}).get(i, ())))
                for i, keys in names.items()) if old else 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=DATA)
    print(json.dumps(run(parser.parse_args().data_dir), ensure_ascii=False))


if __name__ == '__main__':
    main()
