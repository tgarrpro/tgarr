import io
import socket
import unittest
from unittest.mock import patch

import debrid_transfer as transfer


class Reply:
 def __init__(self,status=200,data=b'abc',headers=None):
  self.status=status; self.data=io.BytesIO(data); self.headers=headers or {}
 def getheader(self,key,default=None): return self.headers.get(key,default)
 def read(self,size): return self.data.read(size)
 def read1(self,size): return self.data.read(size)


class Connection:
 response=None
 instances=[]
 def __init__(self,host,addresses,timeout):
  self.host=host; self.addresses=addresses; self.closed=False; self.instances.append(self)
 def request(self,*args,**kwargs): self.request_args=(args,kwargs)
 def getresponse(self): return self.response
 def close(self): self.closed=True


def answer(ip): return (socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,443))


class Tests(unittest.TestCase):
 def setUp(self): Connection.instances=[]

 def test_pins_public_address_and_streams_without_redirect(self):
  Connection.response=Reply(headers={'Content-Length':'3'})
  with patch.object(socket,'getaddrinfo',return_value=[answer('8.8.8.8')]) as lookup, \
       patch.object(transfer,'_PinnedHTTPS',Connection):
   out=io.BytesIO()
   self.assertEqual(transfer.download('https://files.example/a?token=secret',out,3),3)
  lookup.assert_called_once_with('files.example',443,type=socket.SOCK_STREAM)
  self.assertEqual(out.getvalue(),b'abc')
  conn=Connection.instances[0]
  self.assertEqual(conn.addresses[0][3],('8.8.8.8',443))
  self.assertEqual(conn.request_args[0],('GET','/a?token=secret'))
  self.assertTrue(conn.closed)

 def test_validated_range_appends_only_matching_entity(self):
  Connection.response=Reply(status=206,data=b'cde',headers={'ETag':'"stable"','Content-Range':'bytes 2-4/5','Content-Length':'3'})
  with patch.object(socket,'getaddrinfo',return_value=[answer('8.8.8.8')]),patch.object(transfer,'_PinnedHTTPS',Connection):
   out=io.BytesIO(b'ab'); out.seek(2); seen=[]
   self.assertEqual(transfer.download('https://files.example/a',out,5,offset=2,validator='"stable"',on_validator=seen.append),5)
   self.assertEqual(out.getvalue(),b'abcde'); self.assertEqual(seen,['"stable"'])
   headers=Connection.instances[-1].request_args[1]['headers']
   self.assertEqual(headers['Range'],'bytes=2-'); self.assertEqual(headers['If-Range'],'"stable"')

 def test_changed_or_ignored_range_restarts_from_zero(self):
  Connection.response=Reply(status=200,data=b'vwxyz',headers={'ETag':'"new"','Content-Length':'5'})
  with patch.object(socket,'getaddrinfo',return_value=[answer('8.8.8.8')]),patch.object(transfer,'_PinnedHTTPS',Connection):
   out=io.BytesIO(b'ab'); out.seek(2); seen=[]
   self.assertEqual(transfer.download('https://files.example/a',out,5,offset=2,validator='"old"',on_validator=seen.append),5)
   self.assertEqual(out.getvalue(),b'vwxyz'); self.assertEqual(seen,['"new"'])

 def test_bad_partial_responses_and_weak_etags_never_append(self):
  cases=[{'ETag':'"new"','Content-Range':'bytes 2-4/5'},
         {'ETag':'"old"','Content-Range':'bytes 1-4/5'},
         {'ETag':'W/"old"','Content-Range':'bytes 2-4/5'}]
  with patch.object(socket,'getaddrinfo',return_value=[answer('8.8.8.8')]),patch.object(transfer,'_PinnedHTTPS',Connection):
   for headers in cases:
    out=io.BytesIO(b'ab'); out.seek(2); Connection.response=Reply(status=206,data=b'cde',headers=headers)
    with self.subTest(headers=headers),self.assertRaises(transfer.TransferError):
     transfer.download('https://files.example/a',out,5,offset=2,validator='"old"')
    self.assertEqual(out.getvalue(),b'ab')
  self.assertIsNone(transfer.strong_etag('W/"weak"'))
  self.assertIsNone(transfer.strong_etag('"unsafe\r\n"'))

 def test_mixed_public_private_dns_fails_closed(self):
  with patch.object(socket,'getaddrinfo',return_value=[answer('8.8.8.8'),answer('127.0.0.1')]), \
       patch.object(transfer,'_PinnedHTTPS',Connection):
   with self.assertRaises(transfer.TransferError): transfer.download('https://files.example/a',io.BytesIO(),3)
  self.assertEqual(Connection.instances,[])

 def test_redirect_encoded_and_length_mismatch_fail(self):
  cases=[Reply(status=302),Reply(headers={'Content-Encoding':'gzip'}),
         Reply(headers={'Content-Length':'4'}),Reply(data=b'ab'),Reply(data=b'abcd')]
  with patch.object(socket,'getaddrinfo',return_value=[answer('8.8.8.8')]), \
       patch.object(transfer,'_PinnedHTTPS',Connection):
   for reply in cases:
    Connection.response=reply
    with self.subTest(reply=reply),self.assertRaises(transfer.TransferError):
     transfer.download('https://files.example/a',io.BytesIO(),3)
    self.assertTrue(Connection.instances[-1].closed)

 def test_rejects_local_url_and_request_header_injection(self):
  for url in ('http://example.org/a','https://127.0.0.1/a','https://example.org/a\r\nX:x'):
   with self.subTest(url=url),self.assertRaises(transfer.TransferError):
    transfer.download(url,io.BytesIO(),3)


if __name__=='__main__': unittest.main()
