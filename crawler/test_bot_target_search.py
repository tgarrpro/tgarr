import unittest
from types import SimpleNamespace as NS
import bot_target_search


class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_verified_source_identity_and_allowed_bot_are_saved(self):
        calls=[]
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            def transaction(self): return self
            async def fetch(self,sql,*args):
                if 'FROM bot_index_public_sources' in sql:
                    self_source={'bot_id':7,'chat_id':-100,'sender_id':7,'chat_username':'source','sender_username':'goodbot'}
                    assert "r.state='ready'" in sql and args==(1,'\u4e09\u56fd\u6f14\u4e49')
                    return [self_source]
                return [{'alias':'goodbot'}]
            async def fetchval(self,sql,*args): return True
            async def execute(self,sql,*args): calls.append((sql,args))
        conn=Conn()
        class Pool:
            def acquire(self): return conn
        async def resolve(*args): return 'chat','sender'
        async def fetch(*args):
            text='三国演义 1'
            entity=NS(type=NS(name='TEXT_LINK'),offset=0,length=len(text),url='https://t.me/goodbot?start=abc')
            return [NS(id=5,chat=NS(id=-100),from_user=NS(id=7),text=text,entities=[entity],date=None),
                    NS(id=6,chat=NS(id=-100),from_user=NS(id=8),text=text,entities=[entity],date=None)]
        result=await bot_target_search.search_once(Pool(),None,None,1,'三国演义',fetch=fetch,resolve=resolve)
        self.assertEqual(result,1)
        self.assertEqual(len(calls),2)
        self.assertIn('bot_index_origins',calls[1][0])

    async def test_no_prior_verified_resource_means_no_telegram_query(self):
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def fetch(self,sql,*args): return []
        class Pool:
            def acquire(self): return Conn()
        async def fail(*args): self.fail('must not contact an unverified or private bot')
        self.assertEqual(await bot_target_search.search_once(Pool(),None,None,1,'三国演义',fetch=fail,resolve=fail),0)

    def test_query_validation(self):
        self.assertTrue(bot_target_search.valid_query('三国演义'))
        for value in ('', 'a', 'x\ny', 'a'*81, None):
            self.assertFalse(bot_target_search.valid_query(value))

if __name__=='__main__': unittest.main()
