import unittest
import debrid_config as config


class Conn:
 def __init__(self): self.data={}
 def transaction(self): return self
 async def __aenter__(self): return self
 async def __aexit__(self,*args): pass
 async def fetch(self,*args): return [{'key':k,'value':v} for k,v in self.data.items()]
 async def execute(self,sql,*args):
  if sql.startswith('INSERT'): self.data[args[0]]=args[1]


class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_multiple_checked_accounts_and_retained_credentials(self):
  conn=Conn()
  await config.save(conn,{'enabled':True,'username':'sonarr','password':'password','token':'rd-key'})
  legacy=await config.load_all(conn)
  self.assertTrue(legacy['providers']['real-debrid']['enabled'])
  desired={name:{'enabled':False} for name in config.TOKENS}
  desired['alldebrid']={'enabled':True,'token':'ad-key'}
  desired['torbox']={'enabled':True}
  saved=await config.save_all(conn,{'username':'sonarr','providers':desired})
  self.assertFalse(saved['providers']['real-debrid']['enabled'])
  self.assertTrue(saved['providers']['real-debrid']['configured'])
  self.assertTrue(saved['providers']['torbox']['enabled'])
  self.assertFalse(saved['providers']['torbox']['configured'])
  self.assertEqual([a['provider'] for a in config.active(await config.load_all(conn))],['alldebrid'])
  desired['real-debrid']={'enabled':True}; desired['torbox']={'enabled':True,'token':'tb-key'}
  await config.save_all(conn,{'username':'sonarr','providers':desired})
  self.assertEqual([a['provider'] for a in config.active(await config.load_all(conn))],['real-debrid','alldebrid','torbox'])
  desired['premiumize']={'enabled':'yes'}
  with self.assertRaises(ValueError): await config.save_all(conn,{'username':'sonarr','providers':desired})

 async def test_secrets_never_returned_and_can_be_cleared(self):
  conn=Conn()
  saved=await config.save(conn,{'enabled':True,'username':'sonarr','password':'password-secret','token':'token-secret'})
  self.assertNotIn('token-secret',str(saved)); self.assertNotIn('password-secret',str(saved))
  self.assertTrue(saved['token_configured']); self.assertTrue(saved['password_configured'])
  saved=await config.save(conn,{'enabled':True,'username':'sonarr'})
  self.assertTrue(saved['token_configured'])
  await config.save(conn,{'enabled':True,'provider':'alldebrid','username':'sonarr','token':'other-secret'})
  self.assertEqual((await config.load(conn))['token'],'other-secret')
  await config.save(conn,{'enabled':True,'provider':'real-debrid','username':'sonarr'})
  self.assertEqual((await config.load(conn))['token'],'token-secret')
  saved=await config.save(conn,{'enabled':False,'clear_credentials':True})
  self.assertFalse(saved['token_configured']); self.assertFalse(saved['password_configured'])
  self.assertEqual(conn.data['debrid_token'],''); self.assertEqual(conn.data['debrid_password'],'')

 async def test_rejects_incomplete_or_invalid_settings(self):
  conn=Conn()
  for body in ({'enabled':True},{'enabled':'false'},{'enabled':True,'clear_credentials':True},
               {'enabled':False,'username':'bad\nname'},{'enabled':False,'provider':'unknown'}):
   with self.subTest(body=body),self.assertRaises(ValueError): await config.save(conn,body)


if __name__=='__main__': unittest.main()
