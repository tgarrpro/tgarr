import json
import unittest
import urllib.parse
import debrid_identity
import debrid_manifest
import debrid_torbox as tb
from debrid_real import ProviderError


class Response:
 def __init__(self,data): self.data=json.dumps(data).encode()
 def __enter__(self): return self
 def __exit__(self,*args): pass
 def read(self,n): return self.data[:n]


class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_magnet_status_file_link_and_no_seeding(self):
  h='a'*40; requests=[]
  replies=[{'success':True,'data':{'torrent_id':5,'hash':h}},
   {'success':True,'data':{'id':5,'hash':h,'name':'Example','download_finished':True,'download_present':True,
     'files':[{'id':0,'name':'Show/Episode.mkv','size':3}]}},
   {'success':True,'data':'https://files.example/private'}]
  def opener(req,timeout): requests.append(req); return Response(replies.pop(0))
  provider=tb.TorBox('token-secret',opener)
  self.assertEqual(await provider.add_magnet('magnet:?xt=urn:btih:'+h),'5')
  self.assertEqual(requests[0].get_header('User-agent'),'tgarr/0.5.23')
  self.assertIn(b'name="seed"\r\n\r\n3\r\n',requests[0].data)
  self.assertNotIn('token-secret',requests[0].full_url)
  manifest=debrid_manifest.parse_info(await provider.info('5',h),'5',h)
  self.assertEqual(manifest['files'][0]['path'],'Show/Episode.mkv')
  result=await provider.unrestrict(manifest['links'][0])
  self.assertEqual(result,{'download':'https://files.example/private','filesize':3})
  query=urllib.parse.parse_qs(urllib.parse.urlsplit(requests[-1].full_url).query)
  self.assertEqual((query['torrent_id'],query['file_id'],query['token']),(['5'],['0'],['token-secret']))

 async def test_torrent_upload_validates_hash_and_multipart(self):
  value=b'd4:infod4:name4:test12:piece lengthi16384e6:pieces20:'+b'x'*20+b'ee'
  h=debrid_identity.torrent_hash(value); requests=[]
  def opener(req,timeout): requests.append(req); return Response({'success':True,'data':{'torrent_id':7,'hash':h}})
  self.assertEqual(await tb.TorBox('secret',opener).add_torrent(value),'7')
  self.assertIn(b'Content-Type: application/x-bittorrent',requests[0].data)
  self.assertIn(value,requests[0].data)
  with self.assertRaises(ProviderError): tb.TorBox._added({'torrent_id':7,'hash':'b'*40},h)
  # every download slot in use: TorBox queues the torrent and names no torrent yet
  with self.assertRaises(ProviderError) as queued: tb.TorBox._added({'hash':h,'queued_id':31,'auth_id':'x'},h)
  self.assertEqual((queued.exception.status,queued.exception.code),(None,'QUEUED'))

 async def test_remove_and_progress(self):
  h='a'*40; requests=[]
  replies=[{'success':True,'data':None},{'success':False,'error':'ITEM_NOT_FOUND','data':None},{'success':False,'error':'DATABASE_ERROR','data':None},
           {'success':True,'data':{'id':5,'hash':h,'name':'x','download_finished':False,'download_present':False,'progress':0.4786,
                                   'size':2000,'download_state':'stalled (no seeds)'}}]
  def opener(req,timeout): requests.append(req); return Response(replies.pop(0))
  client=tb.TorBox('token-secret',opener)
  await client.remove('5')
  self.assertTrue(requests[0].full_url.endswith('/torrents/controltorrent'))
  self.assertEqual(json.loads(requests[0].data),{'torrent_id':5,'operation':'delete'})
  await client.remove('5')                                # already gone is gone
  with self.assertRaises(ProviderError): await client.remove('5')
  info=await client.info('5',h)
  got=debrid_manifest.parse_info(info,'5',h)
  self.assertEqual((got['progress'],got['size'],got['stalled']),(47.86,2000,True))

 async def test_a_download_torbox_calls_failed_is_not_one_in_progress(self):
  h='a'*40
  row={'id':5,'hash':h,'name':'x','download_finished':True,'download_present':False,'progress':1,'size':2000,
       'download_state':'failed (processing)','files':None}
  replies=[{'success':True,'data':row},{'success':True,'data':dict(row,download_state='downloading',download_finished=False,progress=0.5)},
           {'success':True,'data':dict(row,download_state='uploading')}]
  client=tb.TorBox('token-secret',lambda req,timeout: Response(replies.pop(0)))
  got=debrid_manifest.parse_info(await client.info('5',h),'5',h)
  self.assertEqual((got['status'],got['files']),('error',[]))
  self.assertEqual((await client.info('5',h))['status'],'downloading')
  self.assertEqual((await client.info('5',h))['status'],'downloading')     # finished but not yet present: still on its way

 async def test_queue_list_and_stated_limits(self):
  h='a'*40; requests=[]
  replies=[{'success':True,'data':[{'id':31,'hash':h.upper(),'name':'x','type':'torrent'},{'id':32,'hash':'not a hash'}]},
           {'success':True,'data':None},{'success':False,'error':'COOLDOWN_LIMIT','data':None},{'success':False,'error':'DATABASE_ERROR','data':None}]
  def opener(req,timeout): requests.append(req); return Response(replies.pop(0))
  client=tb.TorBox('token-secret',opener)
  self.assertEqual(await client.queued(),[h])
  self.assertTrue(requests[0].full_url.startswith('https://api.torbox.app/v1/api/queued/getqueued?type=torrent'))
  self.assertEqual(await client.queued(),[])
  with self.assertRaises(ProviderError) as limit: await client.queued()
  self.assertEqual(limit.exception.status,429)           # a stated limit is waited out, not guessed at
  with self.assertRaises(ProviderError) as unknown: await client.queued()
  self.assertIsNone(unknown.exception.status)

 async def test_incomplete_or_untrusted_metadata_is_rejected(self):
  h='a'*40
  def opener(req,timeout): return Response({'success':True,'data':{'id':1,'hash':h,'download_finished':True,
   'download_present':True,'files':[{'id':1,'name':'../../outside','size':3}]}})
  provider=tb.TorBox('secret',opener)
  with self.assertRaises(ValueError): await provider.info('1',h)
  with self.assertRaises(ValueError): await provider.unrestrict('https://evil.example/_tgarr/1/1/3')
  with self.assertRaises(ValueError): await provider.unrestrict('https://api.torbox.app/_tgarr/1/1/3?token=bad')


if __name__=='__main__': unittest.main()
