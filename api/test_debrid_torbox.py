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
  self.assertEqual(requests[0].get_header('User-agent'),'tgarr/0.5.20')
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

 async def test_incomplete_or_untrusted_metadata_is_rejected(self):
  h='a'*40
  def opener(req,timeout): return Response({'success':True,'data':{'id':1,'hash':h,'download_finished':True,
   'download_present':True,'files':[{'id':1,'name':'../../outside','size':3}]}})
  provider=tb.TorBox('secret',opener)
  with self.assertRaises(ValueError): await provider.info('1',h)
  with self.assertRaises(ValueError): await provider.unrestrict('https://evil.example/_tgarr/1/1/3')
  with self.assertRaises(ValueError): await provider.unrestrict('https://api.torbox.app/_tgarr/1/1/3?token=bad')


if __name__=='__main__': unittest.main()
