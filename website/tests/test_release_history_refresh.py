import datetime
import json
import os
from pathlib import Path
import re
import shutil
import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
ROOT=Path(__file__).parents[1]
LANGS=['zh-CN','zh-TW','en','ja','fr','es','ko']
MATCH=re.search(r'^version: (\d+\.\d+\.\d+)\+(\d+)$',(ROOT.parent/'pubspec.yaml').read_text(),re.M)
assert MATCH
CURRENT,BUILD=MATCH.groups()
def next_version(version):
 prefix,number=version.rsplit('.',1)
 return prefix+'.'+str(int(number)+1)
PREVIOUS=CURRENT.rsplit('.',1)[0]+'.'+str(int(CURRENT.rsplit('.',1)[1])-1)
def env(root):return Environment(loader=FileSystemLoader(root),autoescape=select_autoescape(['html']))
def render(environment,locale,messages):
 return environment.get_template('release-notes.html').render(locale=locale,t=messages,languages={x:x for x in LANGS},page='release-notes',path='/release-notes',site_root='',installed_devices=None)
@pytest.mark.parametrize('locale',LANGS)
def test_new_history_visible_with_previous_process_translation_cache(locale):
 messages=json.loads((ROOT/'locales'/f'{locale}.json').read_text())
 messages['home']['history']=[r for r in messages['home']['history'] if not r[1].startswith('v'+CURRENT+' ')]
 text=render(env(ROOT/'templates'),locale,messages)
 assert text.count('v'+CURRENT+' · ')==1
 assert 'v'+PREVIOUS+' · ' in text
 assert '+'+BUILD not in text
@pytest.mark.parametrize('locale',LANGS)
def test_new_process_history_is_not_duplicated(locale):
 messages=json.loads((ROOT/'locales'/f'{locale}.json').read_text());text=render(env(ROOT/'templates'),locale,messages)
 assert text.count('v'+CURRENT+' · ')==1
 e=env(ROOT/'templates').get_template('release-history-data.html').module.entries
 assert e[locale]==[messages['home']['history'][0]]
def test_same_environment_reloads_content_without_clearing_process_cache(tmp_path):
 shutil.copytree(ROOT/'templates',tmp_path/'templates');environment=env(tmp_path/'templates')
 messages=json.loads((ROOT/'locales/en.json').read_text())
 date=messages['home']['history'][0][0]
 next_date=(datetime.date.fromisoformat(date)+datetime.timedelta(days=1)).isoformat()
 messages['home']['history']=messages['home']['history'][1:]
 assert 'v'+CURRENT in render(environment,'en',messages)
 p=tmp_path/'templates/release-history-data.html';before=p.stat()
 future=next_version(CURRENT)
 p.write_text(p.read_text().replace('v'+CURRENT,'v'+future).replace(date,next_date))
 os.utime(p,ns=(before.st_atime_ns,before.st_mtime_ns+1000000000))
 text=render(environment,'en',messages);assert 'v'+future in text and 'v'+CURRENT not in text
 # Future locale history remains newer, and markup stays escaped.
 later_date=(datetime.date.fromisoformat(next_date)+datetime.timedelta(days=1)).isoformat()
 later=next_version(future)
 messages['home']['history'].insert(0,[later_date,'v'+later+' · future','<script>synthetic</script>'])
 text=render(environment,'en',messages);assert text.index('v'+later)<text.index('v'+future)
 assert '&lt;script&gt;' in text and '<script>synthetic' not in text
