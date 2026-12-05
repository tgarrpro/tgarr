import unittest
from unittest.mock import patch
import bot_batch_capability as cap
class Conn:
 def __init__(self):self.data={}
 async def __aenter__(self):return self
 async def __aexit__(self,*args):pass
 async def fetch(self,sql,keys):return [{'key':k,'value':self.data[k]} for k in keys if k in self.data]
 async def executemany(self,sql,rows):self.data.update(rows)
class Pool:
 def __init__(self):self.conn=Conn()
 def acquire(self):return self.conn
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_old_center_is_not_probed_repeatedly(self):
  pool=Pool();calls=[]
  async def fail(*args):calls.append(1);raise OSError('unsupported')
  with patch.object(cap,'budgeted_post',fail):
   self.assertFalse(await cap.available(pool,None,1000,'instance'))
   self.assertFalse(await cap.available(pool,None,1000,'instance'))
  self.assertEqual(len(calls),1)
 async def test_supported_protocol_is_cached(self):
  pool=Pool();calls=[]
  async def success(*args):
   calls.append(1);return {'status':'ok','protocol':'public-message-attestation-v1','max_groups':20,'max_entries':200}
  with patch.object(cap,'budgeted_post',success):
   self.assertTrue(await cap.available(pool,None,1000,'instance'))
   self.assertTrue(await cap.available(pool,None,1000,'instance'))
  self.assertEqual(len(calls),1)
if __name__=='__main__':unittest.main()
