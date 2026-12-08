import gzip,io,json,unittest
from unittest.mock import patch
import usenet_client
class Reply:
 def __init__(self,body,encoding='gzip'):
  self.data=io.BytesIO(body);self.headers={'content-encoding':encoding}
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def read(self,n):return self.data.read(n)
class Tests(unittest.TestCase):
 def test_search_accepts_bounded_compressed_response(self):
  body=gzip.compress(json.dumps({'cards':[{'name':'Example'}]}).encode());requests=[]
  def open_(req,timeout):requests.append(req);return Reply(body)
  with patch('urllib.request.urlopen',side_effect=open_):
   cards=usenet_client.search('https://example.invalid','news.example.com','Example')
  self.assertEqual(cards,[{'name':'Example'}]);self.assertEqual(requests[0].get_header('Accept-encoding'),'gzip')
 def test_contribution_remains_gzip_and_accepts_plain_response(self):
  requests=[]
  def open_(req,timeout):requests.append(req);return Reply(b'{"ok":true}','')
  with patch('urllib.request.urlopen',side_effect=open_):
   result=usenet_client._call('https://example.invalid','/test',body={'a':1})
  self.assertTrue(result['ok']);self.assertEqual(json.loads(gzip.decompress(requests[0].data)),{'a':1})
 def test_a_window_too_large_is_handed_back_with_what_it_would_take(self):
  sent=[]
  def call(base,path,body=None,**kw): sent.append((path,body)); return {'windows':[]}
  with patch.object(usenet_client,'_call',call):
   usenet_client.lease('https://example.invalid','u','0.5.23','news.example',None,500000,['alt.binaries.x'])
   usenet_client.lease('https://example.invalid','u','0.5.23','news.example',None,500000,['alt.binaries.x'],{63309:514863})
  self.assertNotIn('too_big',sent[0][1])
  self.assertEqual(sent[1][1]['too_big'],[{'id':63309,'need':514863}])
 def test_malformed_compression_and_nonobject_rejected(self):
  for reply in (Reply(b'not-gzip'),Reply(b'[]','')):
   with patch('urllib.request.urlopen',return_value=reply):
    with self.assertRaises(ValueError):usenet_client._call('https://example.invalid','/test')
if __name__=='__main__':unittest.main()
