import unittest
from types import SimpleNamespace
import bot_local_sources

class BudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_background_discovery_preserves_user_request_budget(self):
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            def transaction(self):return self
            async def fetchval(self,*args):return 'knownbot'
            async def execute(self,*args):pass
        conn=Conn()
        class Pool:
            def acquire(self):return conn
        seen=[]
        async def limited(method,call,**kwargs):
            seen.append((method,kwargs))
            return SimpleNamespace(is_bot=False)
        self.assertTrue(await bot_local_sources.resolve_once(Pool(),None,limited,1))
        self.assertEqual(seen[0][0],'resolveUsername')
        self.assertIs(seen[0][1]['user'],False)
        self.assertIs(seen[0][1]['wait'],False)

if __name__=='__main__':unittest.main()
