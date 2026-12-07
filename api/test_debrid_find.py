import unittest
from unittest.mock import patch
import debrid_find as find

H='ab'*20
FEED='http://jackett:9117/api/v2.0/indexers/all/results/torznab'
REPLY=('<?xml version="1.0"?><rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
 '<item><title>Poems</title><size>100</size><link>magnet:?xt=urn:btih:%s&amp;dn=Poems</link><jackettindexer>one</jackettindexer>'
 '<torznab:attr name="seeders" value="3"/></item>'
 '<item><title>Songs</title><link>http://jackett:9117/dl/one/?file=x</link><torznab:attr name="seeders" value="9"/>'
 '<torznab:attr name="size" value="2048"/></item>'
 '<item><title>By hash</title><link>http://elsewhere/x</link><torznab:attr name="infohash" value="%s"/></item>'
 '<item><title>Nothing to fetch by</title><link>ftp://x/y</link></item>'
 '</channel></rss>'%(H,'CD'*20)).encode()


class Tests(unittest.IsolatedAsyncioTestCase):
 def test_feed_addresses(self):
  self.assertEqual(find.clean_feeds(' http://jackett:9117/api/v2.0/indexers/all/results/torznab/ \n\nhttp://prowlarr:9696/3/api\nhttp://prowlarr:9696/3\n'),
                   [FEED,'http://prowlarr:9696/3'])
  for bad in ('ftp://x/y','http://user:pw@host/x','http://host/x?apikey=1','file:///etc/passwd','jackett:9117','\n'.join('http://h/%d'%i for i in range(21))):
   with self.assertRaises(ValueError): find.clean_feeds(bad)

 def test_a_reply_is_read_and_a_hostile_one_refused(self):
  got=find.parse(REPLY,FEED)
  self.assertEqual([(r['title'],r['size'],r['seeders'],bool(r['magnet']),r['link']) for r in got],
                   [('Poems',100,3,True,None),('Songs',2048,9,False,'http://jackett:9117/dl/one/?file=x'),('By hash',None,None,True,None)])
  self.assertEqual(got[0]['hash'],H); self.assertEqual(got[2]['magnet'],'magnet:?xt=urn:btih:'+'cd'*20)
  with self.assertRaises(ValueError): find.parse(b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>',FEED)
  with self.assertRaises(ValueError): find.parse(b'<error code="100" description="Incorrect user credentials"/>',FEED)

 async def test_search_asks_every_feed_for_that_kind_only(self):
  asked=[]
  find._sites.clear()
  def get(url,*a):
   if 't=indexers' in url: raise OSError('no list')
   asked.append(url)
   if 'broken' in url: raise OSError('away')
   return 200,None,REPLY
  results,failed=await find.search([FEED,'http://broken:1/x'],'KEY','music',' so   NG ',get)
  self.assertEqual(failed,1)
  self.assertIn('cat=3000',asked[0]); self.assertIn('q=so+NG',asked[0]); self.assertIn('apikey=KEY',asked[0]); self.assertIn('limit=1000',asked[0])
  # a site that finds nothing answers with whatever is popular: only what is named for the search is listed
  self.assertEqual([r['title'] for r in results],['Songs'])
  self.assertIs(find.found(results[0]['token']),results[0]); self.assertEqual(results[0]['kind'],'music')
  self.assertIsNone(find.found('made-up')); self.assertIsNone(find.found(None))
  self.assertEqual((await find.search([FEED],'KEY','books','something else',get))[0],[])
  for kind,query in (('films','abc'),('books','a'),('books','x'*201)):
   with self.assertRaises(ValueError): await find.search([FEED],'K',kind,query,get)

 async def test_the_most_shared_come_first(self):
  listed=[dict(title=t,size=1,seeders=n,hash=h*40,magnet='magnet:?xt=urn:btih:'+h*40,link=None,feed=FEED,indexer='')
          for t,n,h in (('Old songs',3,'b'),('Songs',9,'a'),('Songs again',9,'a'),('Poems',5,'c'))]
  with patch.object(find,'parse',lambda body,feed:[dict(x) for x in listed]):
   results,_=await find.search(['http://prowlarr:9696/3'],'KEY','music','songs',lambda url,*a:(200,None,b''))
  self.assertEqual([r['title'] for r in results],['Songs','Old songs'])              # and the same torrent once

 async def test_a_feed_over_all_sites_is_asked_site_by_site(self):
  find._sites.clear(); asked=[]
  listing=b'<indexers><indexer id="one"><title>Site One</title></indexer><indexer id="two"/><indexer id="../bad"/></indexers>'
  def get(url,*a):
   asked.append(url)
   if 't=indexers' in url: return 200,None,listing
   if '/indexers/two/' in url: raise OSError('away')
   return 200,None,REPLY
  steps=[x async for x in find.search_each([FEED,'http://prowlarr:9696/3'],'KEY','books','poems',get)]
  self.assertEqual(sorted(u.split('/api?')[0] for u in asked if 't=search' in u),
                   ['http://jackett:9117/api/v2.0/indexers/one/results/torznab','http://jackett:9117/api/v2.0/indexers/two/results/torznab','http://prowlarr:9696/3'])
  self.assertEqual([s[1:3] for s in steps],[(1,3),(2,3),(3,3)])                      # one step for each site as it answers
  self.assertEqual(sorted(len(s[3]) if s[3] is not None else -1 for s in steps),[-1,0,1])   # one failed, one found it, the other had the same
  find._sites.clear()
  def no_list(url,*a):
   if 't=indexers' in url: raise OSError('old Jackett')
   return 200,None,REPLY
  results,failed=await find.search([FEED],'KEY','books','poems',no_list)             # then the one feed is asked as before
  self.assertEqual(([r['title'] for r in results],failed),(['Poems'],0)); find._sites.clear()

 async def test_what_a_job_is_made_from(self):
  results=find.parse(REPLY,FEED)
  self.assertEqual(await find.source(results[0]),{'magnet':results[0]['magnet']})
  magnet='magnet:?xt=urn:btih:'+H
  self.assertEqual(await find.source(results[1],lambda url,limit:(302,magnet,b'')),{'magnet':magnet})
  with self.assertRaises(ValueError): await find.source(results[1],lambda url,limit:(302,'http://evil/x',b''))
  with self.assertRaises(ValueError): await find.source(results[1],lambda url,limit:(200,None,b'not a torrent'))
  elsewhere=dict(results[1],link='http://elsewhere:9117/dl')
  with self.assertRaises(ValueError): await find.source(elsewhere,lambda url,limit:(200,None,b''))


if __name__=='__main__': unittest.main()
