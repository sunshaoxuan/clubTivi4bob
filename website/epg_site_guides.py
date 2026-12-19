"""Schedules from broadcasters' and operators' own guide pages, as XMLTV files.

Some large guides exist only as web pages or page data. This job reads those, slowly,
for the channels of our catalogue only, and writes one XMLTV file per site. From there
they are ordinary guides: epg_public_guides matches, compares and publishes them.

A site is read only while its robots.txt allows the pages in question, and under our own
name. Sites that refuse it, ask for a token, or check for a browser are not used.
"""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import gzip
import html
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
from xml.sax.saxutils import escape, quoteattr
from zoneinfo import ZoneInfo

from catalog_inventory import DATA
import epg_discovery as discovery
import epg_guide_index as index
from epg_guide_index import HOUR, loose_key, source
from epg_ingest import EpgError, NoRedirect
from process_channel_inventory import _HTTPSHandler
from source_registry import validate_public_url

AGENT = 'BobTV-EPG-Validator/1.0'
FOLDER = 'site-guides'
DAYS = 2
PAUSE = 1.0  # seconds between two pages of one site
RUN_SECONDS = 1200
MAX_PAGE = 16 << 20


class Reader:
    """Pages of one site: bounded, one at a time, and only those its robots.txt allows."""

    def __init__(self, opener=None, pause=PAUSE, sleep=time.sleep, clock=time.monotonic):
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(), _HTTPSHandler())
        self.pause, self.sleep, self.clock = pause, sleep, clock
        self.rules, self.started, self.pages = {}, clock(), 0

    def _open(self, url):
        validate_public_url(url.partition('?')[0])
        try:
            with self.opener.open(urllib.request.Request(url, headers={'User-Agent': AGENT}), timeout=30) as response:
                body = response.read(MAX_PAGE + 1)
        except urllib.error.HTTPError as error:
            raise EpgError('http_' + str(error.code)) from None
        if len(body) > MAX_PAGE:
            raise EpgError('compressed_size_limit')
        return body

    def allowed(self, url):
        host = '/'.join(url.split('/')[:3])
        if host not in self.rules:
            rules = urllib.robotparser.RobotFileParser()
            try:
                text = self._open(host + '/robots.txt').decode('utf8', 'replace')
                rules.parse([] if text.lstrip().startswith('<') else text.splitlines())
            except (EpgError, OSError) as error:
                # No such file means no rules; anything else is no permission.
                rules.parse([] if str(error) in ('http_404', 'http_410', 'http_400') else ['User-agent: *', 'Disallow: /'])
            rules.modified()
            self.rules[host] = rules
        return self.rules[host].can_fetch(AGENT, url)

    def __call__(self, url):
        if self.clock() - self.started > RUN_SECONDS:
            raise EpgError('fetch_deadline')
        if not self.allowed(url):
            raise EpgError('robots_disallow')
        if self.pages:
            self.sleep(self.pause)
        self.pages += 1
        return self._open(url)


def text_of(markup):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', markup)).split())


def days(now, zone, count=DAYS):
    first = datetime.fromtimestamp(now, zone).date()
    return [first + timedelta(days=n) for n in range(count)]


def batches(values, size):
    values = sorted(values)
    return [values[i:i + size] for i in range(0, len(values), size)]


def each(ids, rows):
    """Rows of all channels. One broken page costs that page, many broken ones the site."""
    failures = 0
    for own in sorted(ids):
        try:
            found = list(rows(own))
        except (EpgError, OSError, ValueError, KeyError, TypeError) as error:
            if str(error) in ('robots_disallow', 'http_403', 'http_429', 'fetch_deadline'):
                raise
            failures += 1
            if failures > 5 and failures * 4 > len(ids):
                raise EpgError('guide_unavailable') from None
            continue
        yield from found


class Gatotv:
    """Latin America and Spain. Hours are those of the reader's address; the page says which."""
    home = page = 'https://www.gatotv.com/canales_de_tv'

    def channels(self, read):
        found = {}
        for own, name in re.findall(r'href="(?:https://www\.gatotv\.com)?/canal/([^"/]+)"[^>]*>(.*?)</a>',
                                    read(self.page).decode('utf8', 'replace'), re.S):
            if text_of(name):
                # Every name begins with "Canal", whether the station's does or not. With a
                # region behind it the bare name would be that of the original station.
                found[html.unescape(own)] = [text_of(name), *([text_of(name)[6:]] if re.match(r'Canal [^(]+$', text_of(name)) else [])]
        return found

    def programmes(self, read, ids, now):
        def station(own):
            # The day before covers readers whose date is behind UTC.
            for day in days(now - 12 * HOUR, timezone.utc, DAYS + 1):
                yield from self.parse(own, day, read(f'https://www.gatotv.com/canal/{own}/{day}').decode('utf8', 'replace'))
        return each(ids, station)

    def parse(self, own, day, page):
        offset = re.search(r'utcOffset:\s*(-?\d{1,2}(?:\.\d+)?)\b', page)
        if not offset or abs(float(offset[1])) > 14:
            raise EpgError('missing_timezone')
        zone = timezone(timedelta(hours=float(offset[1])))
        rows = re.findall(r'<tr class="tbl_EPG_row[^"]*".*?</tr>', page, re.S)
        # The first programme may have begun the evening before.
        moment = datetime.combine(day, datetime.min.time(), zone)
        for number, row in enumerate(rows):
            hours = re.findall(r'<time datetime="(\d\d):(\d\d)"', row)
            title = re.search(r'<div class="div_program_title_on_channel">(.*?)</div>', row, re.S)
            if len(hours) != 2 or not title:
                continue
            begins, ends = (timedelta(hours=int(h), minutes=int(m)) for h, m in hours)
            start, stop = moment + begins, moment + ends
            if number == 0 and begins > ends:
                start -= timedelta(days=1)
            elif stop <= start:
                stop += timedelta(days=1)
            yield own, start.timestamp(), stop.timestamp(), text_of(title[1])


class Delta:
    """The Dutch operator's guide, with the regional stations."""
    home = 'https://www.delta.nl/'
    page, api = 'https://clientapi.tv.delta.nl/channels/list', 'https://clientapi.tv.delta.nl/guide/channels/list'

    def channels(self, read):
        return {str(c['ID']): [c['name']] for c in json.loads(read(self.page)) if c.get('type') == 'TV' and c.get('name')}

    def programmes(self, read, ids, now):
        for group in batches(ids, 20):
            value = json.loads(read(f'{self.api}?start={now - 6 * HOUR}&end={now + DAYS * 24 * HOUR}&includeDetails=false&channels={",".join(group)}'))
            for own in group:
                for item in value.get(own) or ():
                    if not item.get('isFiller'):
                        yield own, item['start'], item['end'], item['title']


class MyTvSuper:
    """TVB's own guide for Hong Kong. It only gives starts; the next start ends a programme."""
    home = 'https://www.mytvsuper.com/'
    page, api = 'https://content-api.mytvsuper.com/v1/channel/list?platform=web', 'https://content-api.mytvsuper.com/v1/epg'
    zone = ZoneInfo('Asia/Hong_Kong')

    def channels(self, read):
        found = {}
        for channel in json.loads(read(self.page))['channels']:
            names = [re.sub(r'\s*\((?:免費|Free)\)$', '', n) for n in (channel.get('name_tc'), channel.get('name_en')) if n]
            # On its own pages the broadcaster leaves its name out of "TVB娛樂新聞台".
            names += ['TVB' + n for n in names if re.fullmatch(r'[\u4e00-\u9fff]+台', n)]
            if channel.get('network_code') and names:
                found[channel['network_code']] = names
        return found

    def programmes(self, read, ids, now):
        first, *_, last = days(now, self.zone, DAYS + 1)
        for group in batches(ids, 8):
            yield from self.parse(json.loads(read(f'{self.api}?platform=web&country_code=HK&network_code={",".join(group)}'
                                                  f'&from={first:%Y%m%d}&to={last:%Y%m%d}')))

    def parse(self, value):
        for channel in value:
            rows = sorted((datetime.strptime(p['start_datetime'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=self.zone).timestamp(),
                           re.sub(r'\[[^\]]{1,12}\]', '', p.get('programme_title_tc') or p.get('programme_title_en') or '').strip())
                          for day in channel.get('item') or () for p in day.get('epg') or ())
            for (start, title), (stop, _) in zip(rows, rows[1:]):
                yield channel['network_code'], start, stop, title


# Name: (reader, countries whose stations may be matched by name, site in the iptv-org list, options).
SITES = {
    'mytvsuper': (MyTvSuper(), ('HK',), 'mytvsuper.com', {}),
    'delta': (Delta(), ('NL',), 'webtv.delta.nl', {}),
    # The hours depend on the reader's address, so other guides have to confirm the clock.
    'gatotv': (Gatotv(), (), 'gatotv.com', {'second': True}),
}
REFRESH = 10 * HOUR


def guides():
    """These sites as guides of epg_public_guides."""
    return [source('site-' + name, site.home, site.home, countries, 2 * HOUR, file=f'{FOLDER}/{name}.xml.gz', direct=listed, **options)
            for name, (site, countries, listed, options) in SITES.items()]


def wanted(cards, stations, countries, direct):
    """The site's channels that we have a card for."""
    known = cards.knows(countries) if countries else set()
    return {own for own, names in stations.items() if re.fullmatch(r'[\w.~%+-]{1,200}', own)
            and (cards.by_id({}, own, direct, {loose_key(n) for n in names})[1] or any(loose_key(n) in known for n in names))}


def write(path, stations, rows):
    """One XMLTV file; returns channels and programmes, and replaces nothing with nothing."""
    by, stamp = {}, lambda t: datetime.fromtimestamp(t, timezone.utc).strftime('%Y%m%d%H%M%S +0000')
    for own, start, stop, title in rows:
        if title and stop > start:
            by.setdefault(own, set()).add((int(start), int(stop), title))
    if not by:
        raise EpgError('no_programmes')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    pending = path.with_name('.' + path.name + '.new')
    with gzip.open(pending, 'wt', encoding='utf8') as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv>\n')
        clean = lambda s: re.sub(r'[\x00-\x1f\x7f\ufffe\uffff]', ' ', s)
        for own in sorted(by):
            out.write(f'<channel id={quoteattr(own)}>' + ''.join(f'<display-name>{escape(clean(n))}</display-name>' for n in stations[own]) + '</channel>\n')
        for own in sorted(by):
            for start, stop, title in sorted(by[own]):
                out.write(f'<programme start="{stamp(start)}" stop="{stamp(stop)}" channel={quoteattr(own)}><title>{escape(clean(title))}</title></programme>\n')
        out.write('</tv>\n')
    os.replace(pending, path)
    return len(by), sum(map(len, by.values()))


def run(root=DATA, *, now=None, reader=Reader, only=None):
    """Read the site that has waited longest, so one run stays short."""
    from epg_public_guides import Cards
    now = int(time.time()) if now is None else now
    directory = Path(root) / 'epg'
    folder = directory / FOLDER
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    result = {'stage': 'site_guides', 'checkedAtUtc': now, 'state': 'idle', 'error': None, 'sites': len(SITES)}
    with (directory / 'site-guides.lock').open('a') as owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**result, 'state': 'already_running'}
        try:
            tried = json.loads((folder / 'state.json').read_text(encoding='utf8'))
        except (OSError, ValueError):
            tried = {}
        ready = sorted((tried.get(name, {}).get('next', 0), name) for name in SITES if only in (None, name))
        if not ready or ready[0][0] > now and only is None:
            return result
        name = ready[0][1]
        site, countries, listed, _ = SITES[name]
        known = index.load(directory)
        direct = known.get('direct', {}).get(listed, {})
        cards = Cards(discovery.catalog_index(root).values(), known.get('names', {}), known.get('renamed', {}))
        del known
        failures, read = tried.get(name, {}).get('failures', 0), reader()
        try:
            stations = site.channels(read)
            ids = wanted(cards, stations, countries, direct)
            channels, programmes = write(folder / f'{name}.xml.gz', stations, site.programmes(read, ids, now))
            result.update(state='updated', channels=channels, programmes=programmes)
            tried[name] = {'next': now + REFRESH, 'failures': 0, 'channels': channels, 'readAt': now}
        except (EpgError, OSError, ValueError, KeyError, TypeError) as error:
            # The file of the last good run stays and runs out by itself.
            code = str(error) if isinstance(error, EpgError) else 'guide_unavailable'
            result.update(state='failed', error=code)
            tried[name] = {**tried.get(name, {}), 'next': now + min(24 * HOUR, HOUR * 2 ** min(failures, 5)), 'failures': failures + 1, 'error': code}
        result.update(site=name, pages=read.pages)
        pending = folder / '.state.json.new'
        pending.write_text(json.dumps(tried), encoding='utf8')
        os.replace(pending, folder / 'state.json')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=DATA)
    parser.add_argument('--site', choices=sorted(SITES))
    args = parser.parse_args()
    print(json.dumps(run(args.data_dir, only=args.site), ensure_ascii=False))


if __name__ == '__main__':
    main()
