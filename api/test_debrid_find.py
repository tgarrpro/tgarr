import unittest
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
  def get(url,*a):
   asked.append(url)
   if 'broken' in url: raise OSError('away')
   return 200,None,REPLY
  results,failed=await find.search([FEED,'http://broken:1/x'],'KEY','music',' some   songs ',get)
  self.assertEqual(failed,1)
  self.assertIn('cat=3000',asked[0]); self.assertIn('q=some+songs',asked[0]); self.assertIn('apikey=KEY',asked[0])
  self.assertEqual([r['title'] for r in results],['Songs','Poems','By hash'])           # most shared first
  self.assertIs(find.found(results[0]['token']),results[0]); self.assertEqual(results[0]['kind'],'music')
  self.assertIsNone(find.found('made-up')); self.assertIsNone(find.found(None))
  for kind,query in (('films','abc'),('books','a'),('books','x'*201)):
   with self.assertRaises(ValueError): await find.search([FEED],'K',kind,query,get)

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
