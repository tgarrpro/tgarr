import ast,html,re,unittest,os,bot_link_title
from pathlib import Path
source_path=Path(os.environ.get('TGARR_TEST_API_MAIN','api_main.py'))
if not source_path.exists() and 'TGARR_TEST_API_MAIN' not in os.environ:source_path=Path('main.py')
source=source_path.read_text(encoding='utf8')
nodes=[n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name in ('_bot_item_xml','_bot_offered_title','_bot_known_quality','_bot_spoken_version')]
module=ast.Module(body=nodes,type_ignores=[]);ns={'html':html,'re':re,'bot_link_title':bot_link_title,'_rewrite_release_title_sync':lambda r:r['name'],'_category_id':lambda r:5000}
exec(compile(module,'api_main.py','exec'),ns)
class Tests(unittest.TestCase):
 def row(self):return {'guid':'test','name':'\u4e09\u56fd\u6f14\u4e49 7 \u7535\u89c6\u5267','category':'tv','season':1,'episode':7,'size_bytes':3,'posted_at':None}
 def test_explicit_tv_gets_sonarr_readable_episode(self):
  xml=ns['_bot_item_xml'](self.row(),'http://local','key')
  self.assertIn('S01E07',xml);self.assertIn('name="season" value="1"',xml);self.assertIn('name="episode" value="7"',xml)
 def test_mismatch_is_not_rewritten(self):
  r=self.row();r['episode']=8
  self.assertNotIn('S01E08',ns['_bot_item_xml'](r,'http://local','key'))
 def test_existing_alias_is_preserved(self):
  old=ns['_rewrite_release_title_sync'];ns['_rewrite_release_title_sync']=lambda r:'Alias.S01E07'
  try:self.assertIn('Alias.S01E07',ns['_bot_item_xml'](self.row(),'http://local','key'))
  finally:ns['_rewrite_release_title_sync']=old
 def test_bare_episode_and_film_names(self):
  r=self.row();r['name']='三体 13';r['episode']=13
  self.assertIn('三体.S01E13',ns['_bot_item_xml'](r,'http://local','key'))
  r=self.row();r.update(name='流浪地球',category='movie',season=None,episode=None,movie_year=2019)
  self.assertIn('<title>流浪地球.2019</title>',ns['_bot_item_xml'](r,'http://local','key'))
 def test_a_fetched_file_is_offered_with_the_resolution_its_video_has(self):
  r=self.row();r['quality']='720p'
  self.assertIn('<title>三国演义.S01E07.720p.WEBRip-tgarr</title>',ns['_bot_item_xml'](r,'http://local','key'))
  r=self.row();r.update(name='流浪地球',category='movie',season=None,episode=None,movie_year=2019,quality='1080p')
  self.assertIn('<title>流浪地球.2019.1080p.WEBRip-tgarr</title>',ns['_bot_item_xml'](r,'http://local','key'))
 def test_a_link_not_fetched_yet_claims_no_resolution(self):
  for unknown in (None,'','HD'):
   r=self.row();r['quality']=unknown
   self.assertIn('<title>三国演义.S01E07</title>',ns['_bot_item_xml'](r,'http://local','key'))
 def test_a_link_marked_with_its_spoken_version_is_an_episode_of_the_series_and_says_which(self):
  r=self.row();r.update(name='大时代(粤语) 9',episode=9)
  self.assertIn('<title>大时代.S01E09.YUE</title>',ns['_bot_item_xml'](r,'http://local','key'))
  r['quality']='720p'
  self.assertIn('<title>大时代.S01E09.YUE.720p.WEBRip-tgarr</title>',ns['_bot_item_xml'](r,'http://local','key'))
  old=ns['_rewrite_release_title_sync'];ns['_rewrite_release_title_sync']=lambda r:'The.Greed.Of.Man.S01E09.WEBRip-tgarr'
  try:
   self.assertIn('<title>The.Greed.Of.Man.S01E09.YUE.WEBRip-tgarr</title>',ns['_bot_item_xml'](r,'http://local','key'))
   r['name']='大时代 9'
   self.assertIn('<title>The.Greed.Of.Man.S01E09.WEBRip-tgarr</title>',ns['_bot_item_xml'](r,'http://local','key'))
  finally:ns['_rewrite_release_title_sync']=old
if __name__=='__main__':unittest.main()
