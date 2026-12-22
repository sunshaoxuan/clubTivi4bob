import copy
import json
import os
from pathlib import Path
import shutil
import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
ROOT=Path(__file__).parents[1]
LANGS=['zh-CN','zh-TW','en','ja','fr','es','ko']
def env(root):return Environment(loader=FileSystemLoader(root),autoescape=select_autoescape(['html']))
def render(environment,locale,messages):
 return environment.get_template('release-notes.html').render(locale=locale,t=messages,languages={x:x for x in LANGS},page='release-notes',path='/release-notes',site_root='',installed_devices=None)
@pytest.mark.parametrize('locale',LANGS)
def test_new_history_visible_with_previous_process_translation_cache(locale):
 messages=json.loads((ROOT/'locales'/f'{locale}.json').read_text())
 messages['home']['history']=[r for r in messages['home']['history'] if not r[1].startswith('v1.4.17 ')]
 text=render(env(ROOT/'templates'),locale,messages)
 assert text.count('v1.4.17 · ')==1
 assert 'v1.4.16 · ' in text
 assert '+22' not in text
@pytest.mark.parametrize('locale',LANGS)
def test_new_process_history_is_not_duplicated(locale):
 messages=json.loads((ROOT/'locales'/f'{locale}.json').read_text());text=render(env(ROOT/'templates'),locale,messages)
 assert text.count('v1.4.17 · ')==1
 e=env(ROOT/'templates').get_template('release-history-data.html').module.entries
 assert e[locale]==[messages['home']['history'][0]]
def test_same_environment_reloads_content_without_clearing_process_cache(tmp_path):
 shutil.copytree(ROOT/'templates',tmp_path/'templates');environment=env(tmp_path/'templates')
 messages=json.loads((ROOT/'locales/en.json').read_text());messages['home']['history']=messages['home']['history'][1:]
 assert 'v1.4.17' in render(environment,'en',messages)
 p=tmp_path/'templates/release-history-data.html';before=p.stat()
 p.write_text(p.read_text().replace('v1.4.17','v1.4.18').replace('2026-12-23','2026-12-24'))
 os.utime(p,ns=(before.st_atime_ns,before.st_mtime_ns+1000000000))
 text=render(environment,'en',messages);assert 'v1.4.18' in text and 'v1.4.17' not in text
 # Future locale history remains newer, and markup stays escaped.
 messages['home']['history'].insert(0,['2026-12-25','v1.4.19 · future','<script>synthetic</script>'])
 text=render(environment,'en',messages);assert text.index('v1.4.19')<text.index('v1.4.18')
 assert '&lt;script&gt;' in text and '<script>synthetic' not in text
