import unittest
from unittest.mock import AsyncMock,patch
import bot_bootstrap_report as b
class Context:
 async def __aenter__(self):return self
 async def __aexit__(self,*args):pass
 async def fetchval(self,*args):return 'instance'
 async def fetch(self,*args):return [{'alias':'examplebot'}]
 async def execute(self,*args):pass
class Pool:
 def acquire(self):return Context()
class Tests(unittest.IsolatedAsyncioTestCase):
 async def test_local_discovery_never_uploads_resource_hints(self):
  post=AsyncMock(side_effect=AssertionError('unexpected network upload'))
  with patch.object(b.bot_index,'discover_names',AsyncMock()) as discover:
   self.assertEqual(await b.report_once(Pool(),post,10000),0)
  post.assert_not_awaited();discover.assert_awaited_once()
if __name__=='__main__':unittest.main()
