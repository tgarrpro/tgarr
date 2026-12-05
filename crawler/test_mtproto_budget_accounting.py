import ast,asyncio,json,logging,sys,unittest
from pathlib import Path
from types import SimpleNamespace

path=Path(__file__).with_name('crawler_main.py')
if not path.exists(): path=Path(__file__).with_name('main.py')
tree=ast.parse(path.read_text(encoding='utf8'))
nodes=[n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name in ('_mtproto','_daily_budget_take','_daily_budget_take_locked')]

class BudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_window_wait_charges_daily_only_once(self):
        clock=[100.0]; taken=[]
        async def sleep(seconds): clock[0]+=seconds
        async def take(method,user,who): taken.append(method); return True
        class FloodWait(Exception): pass
        class Revoked(Exception): pass
        ns={'asyncio':SimpleNamespace(sleep=sleep),'time':SimpleNamespace(time=lambda:clock[0]),'sys':sys,
            '_MTPROTO_HALT_UNTIL':{},'_MTPROTO_BG_HALT_UNTIL':{},'_MTPROTO_DAILY_MAX':{'bot_search':12},
            '_MTPROTO_BUDGETS':{'bot_search':(1,60),'default':(30,60)},'_MTPROTO_CALL_LOG':{'bot_search':[100.0]},
            '_MTPROTO_LOCK':asyncio.Lock(),'_daily_budget_take':take,'_utc_day':lambda:'2026-12-03','_REVOKED_AUTH_ERRORS':(Revoked,),
            'FloodWait':FloodWait,'log':logging.getLogger('test')}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'crawler_main.py','exec'),ns)
        ns['_daily_budget_take']=take
        async def call(): return 'sent'
        self.assertEqual(await ns['_mtproto']('bot_search',call),'sent')
        self.assertEqual(taken,['bot_search'])

    async def test_concurrent_calls_cannot_exceed_daily_cap(self):
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def fetchval(self,*args): await asyncio.sleep(0); return None
            async def execute(self,*args): await asyncio.sleep(0)
        class Pool:
            def acquire(self): return Conn()
        ns={'asyncio':asyncio,'json':json,'db_pool':Pool(),'_utc_day':lambda:'2026-12-03',
            '_MTPROTO_DAILY_MAX':{'bot_search':4},'_MTPROTO_DAILY':{},'_MTPROTO_DAILY_BY':{},
            '_MTPROTO_DAILY_LOCK':asyncio.Lock(),'_MTPROTO_BG_SHARE':0.4,'log':logging.getLogger('test')}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'crawler_main.py','exec'),ns)
        out=await asyncio.gather(*(ns['_daily_budget_take']('bot_search',True,'test') for _ in range(30)))
        self.assertEqual(sum(out),4)
        self.assertEqual(ns['_MTPROTO_DAILY']['bot_search'][1],4)

if __name__=='__main__': unittest.main()
