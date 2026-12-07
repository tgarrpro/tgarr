"""A pack for tgarr's own shelves: planned, chosen from, fetched in part (real PostgreSQL)."""
import asyncio,asyncpg,json,os,tempfile
import debrid_jobs as jobs
import debrid_library as lib
import debrid_worker

G=1024**3


async def main():
    c=await asyncpg.connect(os.environ['DB_DSN'])
    try:
        await c.execute('''CREATE TEMP TABLE debrid_jobs(info_hash text primary key,magnet text,torrent bytea,category text,name text,
            state text default 'pending',provider_id text,retry_after timestamptz,created_at timestamptz default now(),updated_at timestamptz default now())''')
        await c.execute('CREATE TEMP TABLE debrid_categories(name text primary key,created_at timestamptz default now())')
        await c.execute('''CREATE TEMP TABLE debrid_job_attempts(info_hash text,provider text,account_fingerprint text,
            rejected_at timestamptz default now(),primary key(info_hash,provider,account_fingerprint))''')
        await jobs.ensure_schema(c)
        class Ctx:
            async def __aenter__(self): return c
            async def __aexit__(self,*a): pass
        class Pool:
            def acquire(self): return Ctx()
        h='1'*40
        names=['/Mag/1953-%02d.pdf'%i for i in range(1,13)]+['/Mag/readme.nfo']
        sizes=[G//6]*12+[100]
        class Provider:
            def __init__(self): self.asked=[]
            async def add_magnet(self,magnet): return 'PACK'
            async def info(self,provider_id,expected_hash=None):
                return {'id':'PACK','hash':h,'status':'downloaded','filename':'Magazine 1953',
                        'files':[{'id':i+1,'path':p,'bytes':s,'selected':1} for i,(p,s) in enumerate(zip(names,sizes))],
                        'links':['https://files.example/%d'%(i+1) for i in range(len(names))]}
            async def unrestrict(self,link):
                i=int(link.rsplit('/',1)[1]); self.asked.append(i)
                return {'download':link,'filesize':sizes[i-1]}
        p=Provider()
        await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h,category='books')
        assert await debrid_worker.submit_once(Pool(),p)=='waiting'
        assert await debrid_worker.poll_once(Pool(),p)=='ready'
        row=await c.fetchrow('SELECT state,awaiting_choice,total_bytes,chosen,files FROM debrid_jobs WHERE info_hash=$1',h)
        assert row['state']=='ready' and row['awaiting_choice'] and row['total_bytes']==12*(G//6)      # the .nfo is not counted
        assert len(json.loads(row['files']))==13 and len(json.loads(row['chosen']))==12
        # nothing is fetched while the choice is open
        assert await jobs.claim_download(c) is None
        with tempfile.TemporaryDirectory() as root:
            assert await debrid_worker.download_once(Pool(),p,root)=='idle' and p.asked==[]
        pack=await lib.listing(c,h)
        assert pack['awaiting'] and [f['shown'] for f in pack['files']].count(False)==1
        for bad in ([],['Mag/not there.pdf'],'Mag/1953-01.pdf'):
            try:
                await lib.choose(c,h,bad); raise AssertionError('a choice must name files of the pack')
            except ValueError: pass
        assert await lib.choose(c,h,['Mag/1953-03.pdf','Mag/1953-07.pdf'])
        assert not await lib.choose(c,h,['Mag/1953-01.pdf'])                  # once chosen, it is on its way
        row=await c.fetchrow('SELECT awaiting_choice,total_bytes FROM debrid_jobs WHERE info_hash=$1',h)
        assert not row['awaiting_choice'] and row['total_bytes']==2*(G//6)
        got=[]
        def transfer(url,output,expected_size,stop=None,**resume):
            got.append(url); output.truncate(expected_size); return expected_size
        os.environ['TGARR_ARR_GID']=str(os.getgid())
        with tempfile.TemporaryDirectory() as root:
            assert await debrid_worker.download_once(Pool(),p,root,transfer)=='completed'
            base=os.path.join(root,'tgarr','debrid-'+h,'Mag')
            assert sorted(os.listdir(base))==['1953-03.pdf','1953-07.pdf']
        assert sorted(p.asked)==[3,7] and len(got)==2                         # only the two were asked of the provider
        assert [r['info_hash'] for r in await lib.unshelved(c)]==[h]
        await lib.shelved(c,h)
        assert await lib.unshelved(c)==[]
        # more of a finished pack: only what is not here yet is fetched, and it is shelved again
        pack=await lib.listing(c,h)
        assert pack['more'] and not pack['awaiting'] and [f['chosen'] for f in pack['files']].count(True)==2
        assert not await lib.more(c,h,['Mag/1953-03.pdf'])                     # that one is here already
        try:
            await lib.more(c,h,['Mag/not there.pdf']); raise AssertionError('more must name files of the pack')
        except ValueError: pass
        assert await lib.more(c,h,['Mag/1953-03.pdf','Mag/1953-09.pdf'])
        row=await c.fetchrow('SELECT state,total_bytes,in_library,chosen,fetched FROM debrid_jobs WHERE info_hash=$1',h)
        assert (row['state'],row['total_bytes'],row['in_library'])==('ready',G//6,False)
        assert len(json.loads(row['chosen']))==3 and len(json.loads(row['fetched']))==2
        assert not await lib.more(c,h,['Mag/1953-10.pdf'])                     # not while it is on its way
        p.asked.clear(); got.clear()
        with tempfile.TemporaryDirectory() as root:
            assert await debrid_worker.download_once(Pool(),p,root,transfer)=='completed'
            assert os.listdir(os.path.join(root,'tgarr','debrid-'+h,'Mag'))==['1953-09.pdf']
        assert p.asked==[9] and len(got)==1
        row=await c.fetchrow('SELECT content_path,chosen FROM debrid_jobs WHERE info_hash=$1',h)
        assert row['content_path']=='tgarr/debrid-'+h+'/'                      # still the folder, not the one new file
        assert lib.chosen_of(row)=={'Mag/1953-03.pdf','Mag/1953-07.pdf','Mag/1953-09.pdf'}   # all three are shelved
        assert [r['info_hash'] for r in await lib.unshelved(c)]==[h]
        await lib.shelved(c,h)
        # a job for Sonarr is none of this: no list kept, nothing to choose, nothing shelved
        h2='2'*40
        class Tv(Provider):
            async def info(self,provider_id,expected_hash=None):
                d=await Provider.info(self,provider_id,expected_hash); d['hash']=h2; return d
        await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h2,category='tv-debrid')
        tv=Tv()
        assert await debrid_worker.submit_once(Pool(),tv)=='waiting'
        assert await debrid_worker.poll_once(Pool(),tv)=='ready'
        row=await c.fetchrow('SELECT awaiting_choice,files,chosen,total_bytes FROM debrid_jobs WHERE info_hash=$1',h2)
        assert not row['awaiting_choice'] and row['files'] is None and row['chosen'] is None and row['total_bytes']==sum(sizes)
        assert await lib.listing(c,h2) is None
        assert (await jobs.claim_download(c))['info_hash']==h2
        # adding a pack again after it failed starts the choice afresh
        await c.execute("UPDATE debrid_jobs SET state='failed' WHERE info_hash=$1",h)
        await jobs.enqueue(c,magnet='magnet:?xt=urn:btih:'+h,category='books')
        row=await c.fetchrow('SELECT state,files,chosen,awaiting_choice,in_library FROM debrid_jobs WHERE info_hash=$1',h)
        assert (row['state'],row['files'],row['chosen'],row['awaiting_choice'],row['in_library'])==('pending',None,None,False,False)
        print('PASS: a pack for the shelves is planned, waits for a choice, and only the chosen files are fetched')
    finally:
        await c.close()

asyncio.run(main())
