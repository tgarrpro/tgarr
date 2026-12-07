import os
import tempfile
import unittest
import stat
from types import SimpleNamespace
from bot_media_download import _persist_for_arr,_cleanup_working_path,_remove_new_arr_output,run_once,_named_episode_file,_arr_filename

class Persist(unittest.TestCase):
    def setUp(self):
        self.old_gid=os.environ.get('TGARR_ARR_GID')
        if hasattr(os,'getgid'): os.environ['TGARR_ARR_GID']=str(os.getgid())

    def tearDown(self):
        if self.old_gid is None: os.environ.pop('TGARR_ARR_GID',None)
        else: os.environ['TGARR_ARR_GID']=self.old_gid

    def test_numeric_episode_filename_gets_only_confirmed_series_mapping(self):
        self.assertEqual(_named_episode_file('60.mp4','Romance of Three Kingdoms',1,60),
                         'Romance of Three Kingdoms.S01E60.mp4')
        self.assertEqual(_named_episode_file('60.mp4','Romance of Three Kingdoms',None,60),'60.mp4')
        self.assertEqual(_named_episode_file('already-named.mp4','Some Show',1,60),'already-named.mp4')
        self.assertNotIn('/',_named_episode_file('60.mp4','Bad/Name',1,60))
    @unittest.skipIf(os.name=='nt','POSIX mode bits required')
    def test_export_is_readable_to_separate_download_client_user(self):
        with tempfile.TemporaryDirectory() as root:
            source=os.path.join(root,'source')
            with open(source,'wb') as f: f.write(b'video')
            os.chmod(source,0o600)
            old=os.umask(0o077)
            try: target=_persist_for_arr(root,source,'11111111-2222-4333-8444-555555555555','video.mp4')
            finally: os.umask(old)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(target)).st_mode)&0o005,0o005)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(target)).st_mode)&0o070,0o070)
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode)&0o004,0o004)

    def test_interrupted_library_temp_file_is_cleaned_only_in_managed_directory(self):
        with tempfile.TemporaryDirectory() as root:
            directory=os.path.join(root,'.tgarr-bot-test'); os.mkdir(directory)
            temporary=os.path.join(directory,'media.part.temp')
            with open(temporary,'wb') as f: f.write(b'partial')
            _cleanup_working_path(root,'.tgarr-bot-test/media.part')
            self.assertFalse(os.path.exists(directory))
            unrelated=os.path.join(root,'important'); os.mkdir(unrelated)
            with open(os.path.join(unrelated,'media.part.temp'),'wb') as f: f.write(b'keep')
            _cleanup_working_path(root,'important/media.part')
            self.assertTrue(os.path.exists(os.path.join(unrelated,'media.part.temp')))

    def test_retry_keeps_existing_identical_file_and_refuses_different_file(self):
        with tempfile.TemporaryDirectory() as root:
            one=os.path.join(root,'one'); two=os.path.join(root,'two')
            with open(one,'wb') as f: f.write(b'video')
            with open(two,'wb') as f: f.write(b'video')
            guid='11111111-2222-4333-8444-555555555555'
            target=_persist_for_arr(root,one,guid,'video.mp4')
            self.assertEqual(_persist_for_arr(root,two,guid,'video.mp4'),target)
            with open(two,'wb') as f: f.write(b'other')
            with self.assertRaises(FileExistsError): _persist_for_arr(root,two,guid,'video.mp4')
            with open(target,'rb') as f: self.assertEqual(f.read(),b'video')

    def test_arr_folder_identifies_episode_and_cleanup_stays_scoped(self):
        with tempfile.TemporaryDirectory() as root:
            source=os.path.join(root,'source')
            with open(source,'wb') as f:f.write(b'video')
            guid='11111111-2222-4333-8444-555555555555'
            target=_persist_for_arr(root,source,guid,'Example.S01E10.mp4')
            self.assertIn('Example.S01E10',os.path.basename(os.path.dirname(target)))
            _remove_new_arr_output(root,target,'11111111-2222-4333-8444-555555555556')
            self.assertTrue(os.path.isfile(target))
            _remove_new_arr_output(root,target,guid)
            self.assertFalse(os.path.exists(target))
            self.assertTrue(os.path.isfile(source))


class TransferGuard(unittest.IsolatedAsyncioTestCase):
    async def test_export_filename_uses_account_scoped_series_alias(self):
        class Conn:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def fetchrow(self,sql,*args):
                if 'FROM bot_media_requests' in sql:
                    assert args==(3,1)
                    return {'source_title':'Example 2 \u7535\u89c6\u5267','release_season':1,'release_episode':2}
                assert args[0]==['Example 2 \u7535\u89c6\u5267','Example']
                return {'canonical_title':'Example','season':None}
        class Pool:
            def acquire(self): return Conn()
        self.assertEqual(await _arr_filename(Pool(),1,3,'2.mp4'),'Example.S01E02.mp4')

    async def test_flood_wait_requeues_persistent_job_without_contacting_bot(self):
        calls=[]
        row=dict(id=3,bot_id=7,reply_message_id=4,file_unique_id='unique',file_name='a.mp4',file_size=1,
                 download_persistent=True,release_guid='11111111-2222-4333-8444-555555555555',
                 start_payload='abc',source_title='x',username='bot')
        class Conn:
            def __init__(self): self.first=True
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            def transaction(self): return self
            async def fetchrow(self,*args):
                if self.first: self.first=False; return None
                return row
            async def execute(self,sql,*args): calls.append(('execute',sql))
            async def fetchval(self,sql,*args): calls.append(('retry',args[-1])); return 3
        conn=Conn()
        class Pool:
            def acquire(self): return conn
        class FloodWait(Exception): value=180
        class Client:
            async def get_me(self): return SimpleNamespace(id=1)
            async def get_messages(self,*args): raise FloodWait()
        async def limited(_name,fn,**kwargs): return await fn()
        async def resolve(*args,**kwargs): self.fail('must not send a new bot request')
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(await run_once(Pool(),Client(),limited,1,root=root,resolve=resolve))
        self.assertIn(('retry',185),calls)
        self.assertTrue(any(kind=='execute' and "state='pending',bytes_done=0" in sql for kind,sql in calls))
        retry_pos=calls.index(('retry',185))
        self.assertFalse(any(kind=='execute' and "state='failed'" in sql for kind,sql in calls[retry_pos+1:]))

    async def test_cross_dc_reservation_precedes_download_and_empty_transfer_is_reported(self):
        calls=[]
        media=SimpleNamespace(file_unique_id='unique')
        message=SimpleNamespace(chat=SimpleNamespace(id=7),from_user=SimpleNamespace(id=7),video=media)
        row=dict(id=3,bot_id=7,reply_message_id=4,file_unique_id='unique',file_name='a.mp4',file_size=1,
                 download_persistent=False,release_guid=None,start_payload='abc',source_title='x',username='bot')
        class Conn:
            def __init__(self): self.first=True
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            def transaction(self): return self
            async def fetchrow(self,*args):
                if self.first: self.first=False; return None
                return row
            async def execute(self,*args): pass
        conn=Conn()
        class Pool:
            def acquire(self): return conn
        class Client:
            async def get_me(self): return SimpleNamespace(id=1)
            async def get_messages(self,*args): return message
            async def download_media(self,*args,**kwargs): calls.append('download'); return None
        async def limited(_name,fn,**kwargs): return await fn()
        async def guard(found):
            self.assertIs(found,media); calls.append('guard'); return 4
        async def empty(dc): calls.append(('empty',dc))
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(await run_once(Pool(),Client(),limited,1,root=root,transfer_guard=guard,transfer_empty=empty))
        self.assertEqual(calls,['guard','download',('empty',4)])

    async def test_a_given_stream_is_used_instead_of_the_library_download(self):
        calls=[]
        media=SimpleNamespace(file_unique_id='unique')
        message=SimpleNamespace(chat=SimpleNamespace(id=7),from_user=SimpleNamespace(id=7),video=media)
        def conn_for(size,grabbed=False):
            row=dict(id=3,bot_id=7,reply_message_id=4,file_unique_id='unique',file_name='a.mp4',file_size=size,
                     download_persistent=grabbed,release_guid='11111111-2222-4333-8444-555555555555' if grabbed else None,
                     start_payload='abc',source_title='x',username='bot')
            class Conn:
                def __init__(self): self.first=True
                async def __aenter__(self): return self
                async def __aexit__(self,*args): pass
                def transaction(self): return self
                async def fetchrow(self,*args):
                    if self.first: self.first=False; return None
                    return row
                async def execute(self,sql,*args): calls.append(('execute',sql))
                async def fetchval(self,sql,*args): calls.append(('saved',args[1] if len(args)>1 else None)); return 3
            conn=Conn()
            class Pool:
                def acquire(self): return conn
            return Pool()
        class Client:
            async def get_me(self): return SimpleNamespace(id=1)
            async def get_messages(self,*args): return message
            async def download_media(self,*args,**kwargs): raise AssertionError('the library download must not run')
        async def limited(_name,fn,**kwargs): return await fn()
        async def guard(found): raise AssertionError('no authorization for each file')
        async def stream(msg,found):
            self.assertIs(msg,message); self.assertIs(found,media)
            yield b'abc'; yield b'de'
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(await run_once(conn_for(5),Client(),limited,1,root=root,transfer_guard=guard,stream=stream))
            kept=[os.path.join(d,f) for d,_,fs in os.walk(root) for f in fs]
            self.assertEqual(len(kept),1)
            with open(kept[0],'rb') as f: self.assertEqual(f.read(),b'abcde')
        self.assertFalse(any(kind=='execute' and "download_state='skipped'" in str(what) for kind,what in calls))
        # nothing came (the authorization was refused inside): a grabbed link is put back, not failed
        calls.clear()
        async def nothing(msg,found):
            return
            yield b''
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(await run_once(conn_for(5,grabbed=True),Client(),limited,1,root=root,transfer_guard=guard,stream=nothing))
        back=[i for i,(kind,what) in enumerate(calls) if kind=='execute' and "state='pending',bytes_done=0" in str(what)]
        self.assertTrue(back)
        self.assertFalse(any(kind=='execute' and "state='failed'" in str(what) for kind,what in calls[back[0]:]))


class DownloadId(unittest.TestCase):
    def test_a_link_grabbed_again_after_a_failure_has_a_new_id(self):
        import bot_arr
        guid='851683dc-a59e-4c91-94f3-37aa8375ae88'
        self.assertEqual(bot_arr.download_id(guid),'tgarr-'+guid)          # as before, for the first grab
        self.assertEqual(bot_arr.download_id(guid,2),'tgarr-'+guid+'-r2')
        self.assertEqual(bot_arr.parse_download_id('tgarr-'+guid),(guid,0))
        self.assertEqual(bot_arr.parse_download_id('tgarr-'+guid+'-r2'),(guid,2))
        for bad in ('tgarr-'+guid+'-r0','tgarr-'+guid+'-r','tgarr-'+guid+'x','sab-'+guid,None,''):
            self.assertIsNone(bot_arr.parse_download_id(bad))
