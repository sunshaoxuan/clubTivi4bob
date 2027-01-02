"""Programme title policy shared by guide intake, stored rows and publication.

Each rule is (audit code, full title or suffix pattern, minimum distinct suffixes).
Thresholds above one require a common nonempty prefix in the same source channel.
Use Python/Dart compatible patterns. Run tools/epg/generate_title_rules.py after edits.
"""
from collections import Counter
from operator import itemgetter
import re

RULES = (
    ('missing_listing', r'(?:.+ - )?(?:tba|to be announced|not available|no (?:(?:program(?:me)?|epg)(?: (?:information|info|data))?|'
     r'information|data)(?: available)?|'
     r'нет (?:данных|программы)|暂无(?:节目|信息|节目单|节目信息)?|暂未提供|未提供|以播出为准|(?:精彩节目|节目预告)(?: -?[0-9]+)?)', 1),
    ('station_dayparts', r'late night|overnight re-run|early morning|live broadcast|morning edition|'
     r'midday programming|afternoon programming|evening prime', 3),
)
_COMPILED = [(code, re.compile(pattern), minimum) for code, pattern, minimum in RULES]


def filter_rows(rows, title=itemgetter('title'), *, channel=None, rejected=None):
    """Return original rows in order, with no edits to titles, times or provenance."""
    groups, removed = {}, {}
    for i, row in enumerate(rows):
        text = ' '.join(title(row).lower().split())
        prefix, _, suffix = text.rpartition(' - ')
        for code, pattern, minimum in _COMPILED:
            if minimum == 1:
                if pattern.fullmatch(text):
                    removed[i] = code
                    break
            elif prefix and pattern.fullmatch(suffix):
                key = (code, channel(row) if channel else None, prefix)
                distinct, indices = groups.setdefault(key, (set(), []))
                distinct.add(suffix)
                indices.append(i)
                if len(distinct) >= minimum:
                    removed.update(dict.fromkeys(indices, code))
                    indices.clear()
                break
    if not removed:
        return rows
    if rejected is not None:
        rejected.update(removed.values())
    return [row for i, row in enumerate(rows) if i not in removed]


def filter_source(parsed, now):
    """Apply per-channel rules before health checks, mapping or storage."""
    rejected = Counter()
    rows = filter_rows(parsed['programmes'], channel=itemgetter('originalChannelId'), rejected=rejected)
    if not rejected:
        return parsed
    current = {p['originalChannelId'] for p in rows if p['startUtc'] <= now < p['endUtc']}
    future = {p['originalChannelId'] for p in rows if p['startUtc'] > now}
    quality = parsed['quality']
    rejected.update(quality.get('rejected', {}))
    quality.update(acceptedProgrammes=len(rows), currentChannels=len(current), futureChannels=len(future),
                   currentAndFutureChannels=len(current & future), rejected=dict(rejected),
                   coverageStartUtc=min((p['startUtc'] for p in rows), default=None),
                   coverageEndUtc=max((p['endUtc'] for p in rows), default=None))
    parsed['programmes'] = rows
    return parsed
