import os,tempfile,unittest
import debrid_view

class Tests(unittest.TestCase):
 def test_job_progress_never_claims_peer_upload(self):
  row={'info_hash':'a'*40,'state':'downloading','name':'Show','category':'tv','total_bytes':100,'completed_bytes':25}
  with tempfile.TemporaryDirectory() as root:
   data=debrid_view.torrent(row,root)
   self.assertEqual((data['state'],data['progress'],data['amount_left'],data['upspeed']),('downloading',0.25,75,0))
 def test_completion_requires_safe_local_path(self):
  row={'info_hash':'a'*40,'state':'completed','total_bytes':100,'completed_bytes':100,'content_path':'../other'}
  with tempfile.TemporaryDirectory() as root:
   self.assertEqual(debrid_view.torrent(row,root)['state'],'error')
   row['content_path']='tgarr/debrid-'+('a'*40)+'/film.mkv'
   parent=os.path.join(root,'tgarr','debrid-'+('a'*40))
   os.makedirs(parent)
   with open(os.path.join(parent,'film.mkv'),'wb') as f: f.write(b'x')
   data=debrid_view.torrent(row,root)
   self.assertEqual(data['state'],'pausedUP'); self.assertEqual(data['content_path'],os.path.join(os.path.realpath(root),'tgarr','debrid-'+('a'*40),'film.mkv'))
 def test_deleted_jobs_are_never_exposed(self):
  with tempfile.TemporaryDirectory() as root:
   with self.assertRaises(ValueError): debrid_view.torrent({'info_hash':'a'*40,'state':'deleted'},root)

if __name__=='__main__': unittest.main()
