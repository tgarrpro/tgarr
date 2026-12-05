import os,subprocess,sys,tempfile,threading,unittest
import debrid_storage as storage
class Tests(unittest.TestCase):
 def test_interrupted_transfer_resumes_only_from_verified_partial(self):
  with tempfile.TemporaryDirectory() as root:
   seen=[]; h='a'*40; key='b'*64
   def first(out,offset,validator,on_validator):
    self.assertEqual((offset,validator),(0,None)); on_validator('"v1"'); out.write(b'ab'); raise OSError('interrupted')
   with self.assertRaises(storage.StorageError): storage.store(root,h,'Show/Episode.mkv',5,first,resume_key=key)
   def second(out,offset,validator,on_validator):
    seen.append((offset,validator)); on_validator('"v1"'); self.assertEqual(out.write(b'cde'),3); return 5
   path=storage.store(root,h,'Show/Episode.mkv',5,second,resume_key=key)
   self.assertEqual(seen,[(2,'"v1"')])
   with open(path,'rb') as f: self.assertEqual(f.read(),b'abcde')
   self.assertEqual([x for x in os.listdir(os.path.dirname(path)) if not x.endswith('.lock')],['Episode.mkv'])
 def test_modified_partial_or_account_forces_full_restart(self):
  for change in ('partial','account'):
   with self.subTest(change=change),tempfile.TemporaryDirectory() as root:
    h='a'*40;key='b'*64
    def first(out,offset,validator,on_validator): on_validator('"v1"');out.write(b'ab');raise OSError()
    with self.assertRaises(storage.StorageError): storage.store(root,h,'ep.mkv',5,first,resume_key=key)
    directory=os.path.join(root,'tgarr','debrid-'+h)
    part=next(x for x in os.listdir(directory) if x.endswith('.part'))
    if change=='partial':
     with open(os.path.join(directory,part),'r+b') as f: f.write(b'xx')
    def second(out,offset,validator,on_validator):
     self.assertEqual((offset,validator),(0,None));on_validator(None);out.write(b'abcde');return 5
    path=storage.store(root,h,'ep.mkv',5,second,resume_key=('c'*64 if change=='account' else key))
    with open(path,'rb') as f:self.assertEqual(f.read(),b'abcde')
 def test_unvalidated_or_incomplete_metadata_is_never_resumed(self):
  for etag in (None,'W/"weak"'):
   with self.subTest(etag=etag),tempfile.TemporaryDirectory() as root:
    h='a'*40
    def first(out,offset,validator,on_validator): on_validator(etag);out.write(b'ab');raise OSError()
    with self.assertRaises(storage.StorageError):storage.store(root,h,'ep.mkv',5,first,resume_key='b'*64)
    self.assertEqual([x for x in os.listdir(os.path.join(root,'tgarr','debrid-'+h)) if not x.endswith('.lock')],[])
 def test_crashed_process_never_resumes_unverified_bytes(self):
  with tempfile.TemporaryDirectory() as root:
   script="""import os,sys,debrid_storage
def fetch(out,offset,validator,on_validator):
 on_validator('\"v1\"');out.write(b'ab');os._exit(9)
debrid_storage.store(sys.argv[1],'a'*40,'ep.mkv',5,fetch,resume_key='b'*64)"""
   result=subprocess.run([sys.executable,'-c',script,root],capture_output=True)
   self.assertEqual(result.returncode,9,result.stderr)
   def retry(out,offset,validator,on_validator):
    self.assertEqual((offset,validator),(0,None));on_validator(None);out.write(b'abcde');return 5
   path=storage.store(root,'a'*40,'ep.mkv',5,retry,resume_key='b'*64)
   with open(path,'rb') as f:self.assertEqual(f.read(),b'abcde')

 def test_crash_after_publish_does_not_truncate_the_final_file(self):
  with tempfile.TemporaryDirectory() as root:
   script="""import os,sys,debrid_storage
original=debrid_storage.os.link
def crash(*a,**kw):
 original(*a,**kw);os._exit(9)
debrid_storage.os.link=crash
def fetch(out,offset,validator,on_validator):
 on_validator(None);out.write(b'abcde');return 5
debrid_storage.store(sys.argv[1],'a'*40,'ep.mkv',5,fetch,resume_key='b'*64)"""
   result=subprocess.run([sys.executable,'-c',script,root],capture_output=True)
   self.assertEqual(result.returncode,9,result.stderr)
   path=os.path.join(root,'tgarr','debrid-'+'a'*40,'ep.mkv')
   def retry(out,offset,validator,on_validator):
    with open(path,'rb') as existing:self.assertEqual(existing.read(),b'abcde')
    self.assertEqual((offset,validator),(0,None));on_validator(None);out.write(b'abcde');return 5
   self.assertEqual(storage.store(root,'a'*40,'ep.mkv',5,retry,resume_key='b'*64),path)
   with open(path,'rb') as f:self.assertEqual(f.read(),b'abcde')

 def test_simultaneous_worker_cannot_delete_or_modify_live_partial(self):
  with tempfile.TemporaryDirectory() as root:
   h='a'*40;start=threading.Event();finish=threading.Event(); errors=[]
   def first(out,offset,validator,on_validator):
    on_validator('"v1"');out.write(b'ab');start.set();finish.wait(5);raise OSError()
   def run():
    try: storage.store(root,h,'ep.mkv',5,first,resume_key='b'*64)
    except storage.StorageError: pass
    except Exception as e: errors.append(type(e).__name__)
   t=threading.Thread(target=run);t.start();self.assertTrue(start.wait(5))
   try:
    with self.assertRaises(storage.StorageError): storage.store(root,h,'ep.mkv',5,first,resume_key='b'*64)
    directory=os.path.join(root,'tgarr','debrid-'+h)
    self.assertTrue(any(x.endswith('.part') for x in os.listdir(directory)))
   finally: finish.set();t.join(5)
   self.assertFalse(t.is_alive());self.assertEqual(errors,[])
if __name__=='__main__': unittest.main()
