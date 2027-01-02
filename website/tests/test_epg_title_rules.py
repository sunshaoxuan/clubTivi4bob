"""Source-independent EPG filtering and offline client parity."""
from pathlib import Path
import runpy
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'website'))
import epg_ingest as ingest
import epg_title_rules as rules


def test_offline_rule_table_is_current():
    generator = runpy.run_path(str(ROOT / 'tools/epg/generate_title_rules.py'))
    assert generator['TARGET'].read_text(encoding='utf-8') == generator['generate']()


@pytest.mark.parametrize('title', ['TBA', '  No  Programme Information Available ', '暂无节目', 'нет данных'])
def test_missing_listings_require_a_full_match(title):
    rows = [{'title': t} for t in (title, 'Late Night', 'TBA Live', 'No Information About Her', 'Film - Early Morning')]
    assert rules.filter_rows(rows) == rows[1:]


def test_platform_data_filtered_by_channel_before_coverage(monkeypatch):
    import epg_pluto
    titles = ['ABC - Early Morning', 'abc - Late Night', 'ABC - Overnight Re-run', 'ABC - Late Night', 'Film']
    rows = [dict(title=t, originalChannelId='a', startUtc=i, endUtc=i+1) for i, t in enumerate(titles)]
    rows.extend([dict(rows[0], originalChannelId='b'), dict(rows[1], originalChannelId='b')])
    monkeypatch.setattr(epg_pluto, 'parse_schedule', lambda *_: {
        'programmes': rows, 'quality': {'rejected': {'expired': 1}}})
    result = ingest.parse_source({'format': 'pluto-json'}, b'', 0)
    assert result['programmes'] == rows[4:]
    assert result['quality'] == dict(acceptedProgrammes=3, currentChannels=1, futureChannels=2,
        currentAndFutureChannels=1, coverageStartUtc=0, coverageEndUtc=5,
        rejected={'expired': 1, 'station_dayparts': 4})
    assert rules.filter_source(result, 0)['programmes'] == rows[4:]


def test_two_slots_or_different_prefixes_keep_original_titles():
    rows = [{'title': t} for t in ['A - Late Night', 'A - Early Morning', 'B - Overnight Re-run', 'A - Late Night']]
    assert rules.filter_rows(rows) == rows
