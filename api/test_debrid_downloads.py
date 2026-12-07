import unittest
from unittest.mock import AsyncMock,patch
import debrid_downloads as d

class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_disabled_avoids_job_query(self):
  conn=type('C',(),{'fetch':AsyncMock()})()
  with patch.object(d.debrid_config,'load_all',AsyncMock(return_value={'providers':{}})):
   self.assertEqual(await d.load(conn),(False,[]))
  conn.fetch.assert_not_awaited()
 async def test_real_job_data_and_html_escape(self):
  row={'info_hash':'a'*40,'name':'<script>','category':'tv','state':'downloading',
       'total_bytes':100,'completed_bytes':25,'content_path':None,'created_at':None,'finished_at':None,
       'provider':'torbox','account_fingerprint':'secret-fingerprint'}
  conn=type('C',(),{'fetch':AsyncMock(return_value=[row])})()
  account={'provider':'torbox','token':'secret','enabled':True,'binding':('torbox','secret-fingerprint')}
  view={'name':'<script>','state':'downloading','total_size':100,'completed':25,'progress':.25}
  with patch.object(d.debrid_config,'load_all',AsyncMock(return_value={})),patch.object(d.debrid_config,'active',return_value=[account]),patch.object(d.debrid_config,'known',return_value=[account]),patch.object(d.debrid_view,'torrent',return_value=view):
   enabled,rows=await d.load(conn)
  rendered=d.render(rows,lambda x:x,lambda n:str(n))
  self.assertTrue(enabled);self.assertIn('&lt;script&gt;',rendered);self.assertIn('25.0%',rendered)
  self.assertNotIn('secret',rendered)
 async def test_a_page_of_a_long_list(self):
  row={'info_hash':'a'*40,'name':'Pack','category':'books','state':'completed','total_bytes':100,'completed_bytes':100,
       'content_path':'tgarr/debrid-'+'a'*40+'/','created_at':None,'finished_at':None,'provider':'torbox',
       'account_fingerprint':'fp','provider_queued':False,'awaiting_choice':False,'pack':True,'more':False}
  counts={'all':1234,'active':30,'completed':1200,'failed':4,'busy':28}
  conn=type('C',(),{'fetch':AsyncMock(return_value=[row]),'fetchrow':AsyncMock(return_value=counts)})()
  account={'provider':'torbox','token':'secret','enabled':True,'binding':('torbox','fp')}
  view={'name':'Pack','state':'completed','total_size':100,'completed':100,'progress':1}
  with patch.object(d.debrid_config,'load_all',AsyncMock(return_value={})),patch.object(d.debrid_config,'active',return_value=[account]),patch.object(d.debrid_config,'known',return_value=[account]),patch.object(d.debrid_view,'torrent',return_value=view):
   enabled,rows,info=await d.page(conn,'  some <name> ','completed',100,5000)
   _,_,other=await d.page(conn,None,'made up',-5)
  self.assertEqual((info['total'],info['busy'],info['show'],info['q'],info['offset'],info['limit']),(1200,28,'completed','some <name>',100,200))
  self.assertEqual((other['show'],other['offset'],other['total']),('all',0,1234))
  sql,*args=conn.fetch.await_args_list[0].args
  self.assertIn("state='completed'",sql); self.assertEqual(args[2:],['some <name>',200,100])
  bar=d.bar(info,lambda x:x)
  self.assertIn('1,200',bar); self.assertIn('show=failed&amp;q=some%20%3Cname%3E',bar); self.assertNotIn('<name>',bar)
  rendered=d.render(rows,lambda x:x,lambda n:str(n))
  self.assertIn('/files">files',rendered)                      # every shelf pack keeps the way to its files
  self.assertNotIn('dl-progress-bar',rendered)                 # a finished job needs no bar
  off=type('C',(),{'fetch':AsyncMock(),'fetchrow':AsyncMock()})()
  with patch.object(d.debrid_config,'load_all',AsyncMock(return_value={'providers':{}})):
   self.assertEqual((await d.page(off))[:2],(False,[])); off.fetch.assert_not_awaited()
 async def test_disabled_account_job_is_paused(self):
  row={'info_hash':'a'*40,'name':'test','category':'','state':'waiting','total_bytes':0,'completed_bytes':0,
       'content_path':None,'created_at':None,'finished_at':None,'provider':'torbox','account_fingerprint':'old'}
  conn=type('C',(),{'fetch':AsyncMock(return_value=[row])})()
  active=[{'binding':('premiumize','new')}];known=active+[{'binding':('torbox','old')}]
  view={'name':'test','state':'pausedDL','total_size':0,'completed':0,'progress':0}
  with patch.object(d.debrid_config,'load_all',AsyncMock(return_value={})),patch.object(d.debrid_config,'active',return_value=active),patch.object(d.debrid_config,'known',return_value=known),patch.object(d.debrid_view,'torrent',return_value=view):
   _,rows=await d.load(conn)
  self.assertEqual(rows[0]['state'],'paused')
if __name__=='__main__':unittest.main()
