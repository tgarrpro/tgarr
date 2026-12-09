"""A bot's second set of one series, cut into another number of parts, is not offered as its episodes."""
import ast,asyncio,unittest,os,arr_link,bot_link_title
from pathlib import Path
source_path=Path(os.environ.get('TGARR_TEST_API_MAIN','api_main.py'))
if not source_path.exists() and 'TGARR_TEST_API_MAIN' not in os.environ:source_path=Path('main.py')
nodes=[n for n in ast.parse(source_path.read_text(encoding='utf8')).body
       if isinstance(n,ast.AsyncFunctionDef) and n.name=='_bot_sets_cut_like_the_series']
class _Log:
 def info(self,*a):pass
class _Conn:
 def __init__(self,total,titles):self.total=total;self.titles=titles;self.asked=[]
 async def fetchval(self,sql,key):self.asked.append(key);return self.total.get(key)
 async def fetch(self,sql,account,bot,heads):
  return [{'source_title':t} for b,t in self.titles if b==bot and any(t.startswith(h) for h in heads)]
class _Pool:
 def __init__(self,conn):self.conn=conn
 def acquire(self):
  conn=self.conn
  class Held:
   async def __aenter__(self):return conn
   async def __aexit__(self,*a):return False
  return Held()
def run(rows,q,total,titles):
 conn=_Conn(total,titles)
 ns={'db_pool':_Pool(conn),'arr_link':arr_link,'bot_link_title':bot_link_title,'_me_id':lambda:1,'log':_Log()}
 exec(compile(ast.Module(body=nodes,type_ignores=[]),'api_main.py','exec'),ns)
 return asyncio.run(ns['_bot_sets_cut_like_the_series'](rows,q)),conn
def link(bot,name):return {'_is_bot':True,'_bot_id':bot,'name':name}
TITLES=[(7,f'大时代(粤语) {n}') for n in range(1,41)]+[(7,f'大时代 {n}') for n in range(1,101)]+[(8,f'大时代 {n}') for n in range(1,41)]
class Tests(unittest.TestCase):
 def test_the_set_that_runs_past_the_last_episode_is_left_out(self):
  rows=[link(7,'大时代(粤语) 9'),link(7,'大时代 9'),link(8,'大时代 9'),{'_is_bot':False,'_bot_id':None,'name':'The.Greed.Of.Man.S01E09'}]
  kept,conn=run(rows,'Greed Of Man',{'greed of man':40},TITLES)
  self.assertEqual([r['name'] for r in kept],['大时代(粤语) 9','大时代 9','The.Greed.Of.Man.S01E09'])
  self.assertEqual([r['_bot_id'] for r in kept],[7,8,None])
  self.assertEqual(conn.asked,['greed of man'])
 def test_nothing_is_left_out_when_the_series_length_is_not_known(self):
  rows=[link(7,'大时代(粤语) 9'),link(7,'大时代 9')]
  self.assertEqual(run(rows,'The Greed Of Man',{},TITLES)[0],rows)
 def test_a_set_as_long_as_the_series_stays(self):
  rows=[link(7,'大时代 9')]
  self.assertEqual(run(rows,'The Greed Of Man',{'greed of man':100},TITLES)[0],rows)
 def test_a_link_that_names_no_episode_stays(self):
  rows=[link(7,'大时代 合集')]
  self.assertEqual(run(rows,'The Greed Of Man',{'greed of man':40},TITLES)[0],rows)
if __name__=='__main__':unittest.main()
