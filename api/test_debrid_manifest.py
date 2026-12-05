import unittest
import debrid_manifest as manifest

class Tests(unittest.TestCase):
 def metadata(self):
  return {'id':'ABC1','hash':'a'*40,'status':'downloaded',
   'files':[{'id':1,'path':'/Series/Episode.mkv','bytes':12,'selected':1}],
   'links':['https://files.example.org/content']}
 def test_valid_manifest(self):
  got=manifest.parse_info(self.metadata(),'ABC1','a'*40)
  self.assertEqual(got['files'][0]['path'],'Series/Episode.mkv')
  self.assertEqual(len(got['links']),1)
 def test_unsafe_paths_and_urls_are_rejected(self):
  for path in ('/../bad','/dir/../../bad','/dir\\bad','//bad','/dir/','/dir/\x00bad'):
   with self.subTest(path=path),self.assertRaises(ValueError): manifest.safe_path(path)
  for url in ('http://example.org/file','https://user:pw@example.org/file','https://127.0.0.1/a',
              'https://[::1]/a','https://example.org:444/a','https://example.org/a#token'):
   with self.subTest(url=url),self.assertRaises(ValueError): manifest.safe_link(url)
 def test_identity_links_and_duplicate_files_fail_closed(self):
  x=self.metadata(); x['hash']='b'*40
  with self.assertRaises(ValueError): manifest.parse_info(x,'ABC1','a'*40)
  x=self.metadata(); x['links']=[]
  with self.assertRaises(ValueError): manifest.parse_info(x,'ABC1','a'*40)
  x=self.metadata(); x['files'].append({'id':2,'path':'/series/episode.mkv','bytes':3,'selected':0})
  with self.assertRaises(ValueError): manifest.parse_info(x,'ABC1','a'*40)

if __name__=='__main__': unittest.main()
