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
