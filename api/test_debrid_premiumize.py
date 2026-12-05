import json
import unittest
import urllib.parse
import debrid_identity
import debrid_manifest
import debrid_premiumize as pm
from debrid_real import ProviderError


class Response:
 def __init__(self,data): self.data=json.dumps(data).encode()
 def __enter__(self): return self
 def __exit__(self,*args): pass
 def read(self,n): return self.data[:n]


class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_isolated_folder_transfer_and_nested_files(self):
  h='a'*40; calls=[]
  def opener(req,timeout):
   calls.append(req); url=urllib.parse.urlsplit(req.full_url); query=urllib.parse.parse_qs(url.query)
   if url.path.endswith('/folder/create'): data={'id':'folder1'}
   elif url.path.endswith('/transfer/create'):
    form=urllib.parse.parse_qs(req.data.decode()); self.assertEqual(form['folder_id'],['folder1'])
    data={'id':'transfer1','name':'Example'}
   elif url.path.endswith('/transfer/list'): data={'transfers':[{'id':'transfer1','status':'finished','name':'Example'}]}
   elif url.path.endswith('/folder/list') and query.get('id')==['folder1']:
    data={'folder_id':'folder1','content':[{'id':'subdir','name':'Show','type':'folder'}]}
   elif url.path.endswith('/folder/list') and query.get('id')==['subdir']:
    data={'folder_id':'subdir','content':[{'id':'file1','name':'Episode.mkv','type':'file','size':3}]}
   elif url.path.endswith('/item/details'):
    data={'id':'file1','folder_id':'subdir','size':3,'link':'https://files.example/private'}
   else: raise AssertionError('unexpected request')
   return Response({'status':'success',**data})
  provider=pm.Premiumize('secret',opener)
  ident=await provider.add_magnet('magnet:?xt=urn:btih:'+h)
  self.assertEqual(pm._unpack(ident),('folder1','transfer1'))
  info=debrid_manifest.parse_info(await provider.info(ident,h),ident,h)
  self.assertEqual(info['files'][0]['path'],'Show/Episode.mkv')
  self.assertEqual(await provider.unrestrict(info['links'][0]),{'download':'https://files.example/private','filesize':3})
  self.assertTrue(all(req.get_header('Authorization')=='Bearer secret' for req in calls))
  self.assertTrue(all('secret' not in req.full_url for req in calls))

 async def test_invalid_folder_identity_and_unsafe_paths_are_rejected(self):
  h='a'*40; ident=pm._pack('folder1','transfer1')
  def opener(req,timeout):
   if req.full_url.endswith('/transfer/list'):
    data={'transfers':[{'id':'transfer1','status':'finished'}]}
   else: data={'folder_id':'someone-elses-folder','content':[]}
   return Response({'status':'success',**data})
  provider=pm.Premiumize('secret',opener)
  with self.assertRaises(ProviderError): await provider.info(ident,h)
  with self.assertRaises(ProviderError): await provider.torrents()
  with self.assertRaises(ValueError): await provider.unrestrict('https://www.premiumize.me/_tgarr/../other/3')
  def limit(req,timeout): return Response({'status':'error','code':'account_limit_reached'})
  with self.assertRaises(ProviderError) as error: await pm.Premiumize('secret',limit).add_magnet('magnet:?xt=urn:btih:'+h)
  self.assertEqual(error.exception.status,400)

 async def test_torrent_upload_uses_scoped_folder(self):
  raw=b'd4:infod4:name4:test12:piece lengthi16384e6:pieces20:'+b'x'*20+b'ee'
  debrid_identity.torrent_hash(raw); seen=[]
  def opener(req,timeout):
   seen.append(req)
   return Response({'status':'success','id':'folder1' if req.full_url.endswith('/folder/create') else 'transfer1'})
  ident=await pm.Premiumize('secret',opener).add_torrent(raw)
  self.assertEqual(pm._unpack(ident),('folder1','transfer1'))
  self.assertIn(b'name="folder_id"\r\n\r\nfolder1',seen[-1].data)
  self.assertIn(raw,seen[-1].data)


if __name__=='__main__': unittest.main()
