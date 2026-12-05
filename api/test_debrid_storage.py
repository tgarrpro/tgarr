import os
import tempfile
import unittest

import debrid_storage as storage


def fetch(data):
 def run(output): return output.write(data)
 return run


class Tests(unittest.TestCase):
 def test_atomic_publish_and_crash_recovery(self):
  with tempfile.TemporaryDirectory() as root:
   h='a'*40
   path=storage.store(root,h,'Show/Episode.mkv',3,fetch(b'abc'))
   with open(path,'rb') as f: self.assertEqual(f.read(),b'abc')
   self.assertEqual(os.stat(path).st_gid,int(os.environ.get('TGARR_ARR_GID','1000')))
   self.assertEqual(os.stat(path).st_mode & 0o044,0o044)
   self.assertEqual(storage.store(root,h,'Show/Episode.mkv',3,fetch(b'abc')),path)
   with self.assertRaises(storage.StorageError): storage.store(root,h,'Show/Episode.mkv',3,fetch(b'bad'))
   with open(path,'rb') as f: self.assertEqual(f.read(),b'abc')
   self.assertFalse(any(x.endswith('.part') for x in os.listdir(os.path.dirname(path))))

 def test_partial_failure_never_publishes(self):
  with tempfile.TemporaryDirectory() as root:
   with self.assertRaises(storage.StorageError): storage.store(root,'a'*40,'show.mkv',5,fetch(b'abc'))
   directory=os.path.join(root,'tgarr','debrid-'+'a'*40)
   self.assertEqual(os.listdir(directory),[])

 def test_rejects_traversal_and_symlink_directories(self):
  with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
   with self.assertRaises(ValueError): storage.store(root,'a'*40,'../escape',3,fetch(b'abc'))
   os.mkdir(os.path.join(root,'tgarr'))
   os.symlink(outside,os.path.join(root,'tgarr','debrid-'+'a'*40))
   with self.assertRaises(storage.StorageError): storage.store(root,'a'*40,'escape',3,fetch(b'abc'))
   self.assertEqual(os.listdir(outside),[])

 def test_remove_is_limited_to_the_job_directory(self):
  with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
   path=storage.store(root,'a'*40,'show.mkv',3,fetch(b'abc'))
   with open(os.path.join(outside,'keep'),'w') as f: f.write('keep')
   os.symlink(outside,os.path.join(os.path.dirname(path),'link'))
   storage.remove(root,'a'*40)
   self.assertFalse(os.path.exists(path))
   self.assertTrue(os.path.isfile(os.path.join(outside,'keep')))
   storage.remove(root,'a'*40)


if __name__=='__main__': unittest.main()
