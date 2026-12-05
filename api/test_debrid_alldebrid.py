import json
import unittest
import urllib.parse
import debrid_alldebrid as ad
import debrid_identity
import debrid_manifest
from debrid_real import ProviderError


class Response:
 def __init__(self,payload): self.body=json.dumps(payload).encode()
 def __enter__(self): return self
 def __exit__(self,*args): pass
 def read(self,n): return self.body[:n]


class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_user_information_uses_get(self):
  seen=[]
  def opener(req,timeout):
   seen.append(req); return Response({'status':'success','data':{'user':{'isPremium':False,'isTrial':True}}})
  self.assertTrue((await ad.AllDebrid('secret',opener).user())['user']['isTrial'])
  self.assertEqual(seen[0].get_method(),'GET')
 async def test_add_and_nested_ready_files(self):
  h='a'*40; requests=[]
  replies=[{'status':'success','data':{'magnets':[{'id':123,'hash':h}]}},
   {'status':'success','data':{'magnets':[{'id':123,'statusCode':4,'filename':'Example',
    'files':[{'n':'Show','e':[{'n':'episode.mkv','s':3,'l':'https://alldebrid.com/f/123'}]}]}]}},
   {'status':'success','data':{'link':'https://files.example/secret','filesize':3}}]
  def opener(req,timeout): requests.append(req); return Response(replies.pop(0))
  provider=ad.AllDebrid('test-secret',opener)
  self.assertEqual(await provider.add_magnet('magnet:?xt=urn:btih:'+h),'123')
  self.assertEqual(requests[0].get_header('Authorization'),'Bearer test-secret')
  self.assertNotIn('test-secret',requests[0].full_url)
  self.assertEqual(urllib.parse.parse_qs(requests[0].data.decode())['magnets[]'][0],'magnet:?xt=urn:btih:'+h)
  info=debrid_manifest.parse_info(await provider.info('123',h),'123',h)
  self.assertEqual(info['files'][0]['path'],'Show/episode.mkv')
  self.assertEqual(await provider.unrestrict(info['links'][0]),{'download':'https://files.example/secret','filesize':3})
  def http_link(req,timeout): return Response({'status':'success','data':{'link':'http://files.example/x','filesize':3}})
  self.assertEqual((await ad.AllDebrid('secret',http_link).unrestrict('https://alldebrid.com/f/x'))['download'],'https://files.example/x')

 async def test_torrent_file_multipart_and_mismatched_hash(self):
  raw=b'd4:infod4:name4:test12:piece lengthi16384e6:pieces20:'+b'x'*20+b'ee'
  h=debrid_identity.torrent_hash(raw); seen=[]
  def opener(req,timeout):
   seen.append(req); return Response({'status':'success','data':{'files':[{'id':9,'hash':h}]}})
  provider=ad.AllDebrid('secret',opener)
  self.assertEqual(await provider.add_torrent(raw),'9')
  self.assertIn('multipart/form-data;',seen[0].get_header('Content-type'))
  self.assertIn(raw,seen[0].data)
  with self.assertRaises(ProviderError): ad.AllDebrid._added({'magnets':[{'id':9,'hash':'b'*40}]},'magnets',h)

 async def test_ambiguous_recovery_delayed_and_bad_tree_are_safe(self):
  def opener(req,timeout): return Response({'status':'success','data':{'magnets':[{'id':1,'statusCode':4,
   'files':[{'n':'..','e':[{'n':'x','s':1,'l':'https://alldebrid.com/f/x'}]}]}]}})
  provider=ad.AllDebrid('secret',opener)
  with self.assertRaises(ValueError): await provider.info('1','a'*40)
  with self.assertRaises(ProviderError): await provider.torrents()
  def delayed(req,timeout): return Response({'status':'success','data':{'delayed':123}})
  with self.assertRaises(ProviderError): await ad.AllDebrid('secret',delayed).unrestrict('https://alldebrid.com/f/x')
  def limit(req,timeout): return Response({'status':'error','error':{'code':'MAGNET_TOO_MANY_ACTIVE'}})
  with self.assertRaises(ProviderError) as error: await ad.AllDebrid('secret',limit).add_magnet('magnet:?xt=urn:btih:'+'a'*40)
  self.assertEqual(error.exception.status,429)


if __name__=='__main__': unittest.main()
