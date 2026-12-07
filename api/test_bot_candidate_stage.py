import re,unittest
from unittest.mock import AsyncMock,patch
import bot_candidate_catalog as cat

RX=re.compile('never-matches-anything')
def item(title): return {'bot_id':1,'start':'p'+str(abs(hash(title))),'title':title,'audience':'sfw','direct_origin':False}


class Tests(unittest.IsolatedAsyncioTestCase):
 async def staged(self,titles,call):
  with patch.object(cat,'_found',AsyncMock(return_value=[item(x) for x in titles])) as found, \
       patch.object(cat,'_stage',AsyncMock(return_value=0)) as stage:
   await call()
   return [(i['title'],kind) for i,kind in stage.await_args.args[2]],found.await_args.args[2]

 async def test_only_episodes_of_exactly_that_series(self):
  titles=['三体 13','三体 电视剧13','三体前传 13','新三体 13','三体 113','三体 第二季 13','三体']
  got,query=await self.staged(titles,lambda:cat.stage_tv(None,7,'三体',1,13,'sfw',RX,RX))
  self.assertEqual(query,'三体 13')
  self.assertEqual(got,[('三体 13',('tv',1,13,None)),('三体 电视剧13',('tv',1,13,None))])
  got,_=await self.staged(titles,lambda:cat.stage_tv(None,7,'三体 (2023)',2,None,'sfw',RX,RX))
  self.assertEqual(got,[('三体 第二季 13',('tv',2,13,None))])

 async def test_only_films_of_exactly_that_name(self):
  titles=['流浪地球','流浪地球 2','《流浪地球》 科幻 中国','流浪地球 13 电视剧','《流浪地球》 国产剧','流浪地球幕后']
  got,query=await self.staged(titles,lambda:cat.stage_movie(None,7,'流浪地球 2019','sfw',RX,RX))
  self.assertEqual(query,'流浪地球')
  self.assertEqual(got,[('流浪地球',('movie',None,None,2019)),('《流浪地球》 科幻 中国',('movie',None,None,2019))])

 async def test_a_name_too_short_to_be_sure_of_offers_nothing(self):
  with patch.object(cat,'_found',AsyncMock()) as found:
   self.assertEqual(await cat.stage_tv(None,7,'!',None,None,'sfw',RX,RX),0)
   self.assertEqual(await cat.stage_movie(None,7,'2019','sfw',RX,RX),0)
   found.assert_not_awaited()


if __name__=='__main__': unittest.main()
