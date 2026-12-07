"""Books that arrive through Debrid, kept for tgarr's own reader.

Sonarr and Radarr take what they asked for out of their own categories. A download
client category named here belongs to nobody else: what finishes in it is put on tgarr's
own shelves, like a file from Usenet or the Internet Archive. tgarr still finds nothing
by itself - the job comes from whatever program the household points at the download
client with that category.

A pack can hold a thousand issues. Nothing of a large pack is fetched until someone has
said which files are wanted.
"""
import json
import re

import localfiles

# download-client category -> the made-up source its files are shelved under
CATEGORIES={'books':'debrid','books-18':'debrid18','music':'debrid'}
ADULT_ROOT='debrid18'
# above this, a pack of several files waits for a choice instead of being fetched whole
ASK_BYTES=1024**3
_HASH=re.compile(r'^[0-9a-f]{40}$')


def root_of(category):
    return CATEGORIES.get(category) if isinstance(category,str) else None


def wanted(files):
    """Of a pack's files, those a shelf can show: no samples of nothing, no .nfo, no .exe."""
    return [f for f in files if localfiles.classify(f['path'],known_only=True)]


def plan(files):
    """(what the worker may fetch, whether a person must choose first)."""
    keep=wanted(files) or list(files)
    ask=len(keep)>1 and sum(f['size'] for f in keep)>ASK_BYTES
    return [f['path'] for f in keep],ask


def _files(value):
    if isinstance(value,str): value=json.loads(value)
    if not isinstance(value,list): raise ValueError('invalid file list')
    return value


async def record(conn,info_hash,provider_id,files):
    """Keep the pack's list of files and the first plan; the size is that of the plan."""
    listing=[{'path':f['path'],'size':f['size']} for f in files]
    chosen,ask=plan(listing)
    keep=set(chosen)
    total=sum(f['size'] for f in listing if f['path'] in keep)
    done=await conn.fetchval('''UPDATE debrid_jobs SET files=$3::jsonb,chosen=$4::jsonb,awaiting_choice=$5,updated_at=now()
        WHERE info_hash=$1 AND provider_id=$2 AND state='checking' RETURNING info_hash''',
        info_hash,provider_id,json.dumps(listing),json.dumps(chosen),ask)
    return total if done else None


def _path_order(path):
    """Folder by folder, by name, with numbers in their own order: issue 9 before issue 10."""
    return [[(0,int(part),'') if part.isdigit() else (1,0,part) for part in re.split(r'(\d+)',piece.casefold()) if part]
            for piece in path.split('/')]


async def listing(conn,info_hash):
    if not isinstance(info_hash,str) or not _HASH.fullmatch(info_hash): return None
    row=await conn.fetchrow('''SELECT name,category,state,files,chosen,awaiting_choice FROM debrid_jobs
        WHERE info_hash=$1 AND state<>'deleted' AND files IS NOT NULL''',info_hash)
    if not row or not root_of(row['category']): return None
    keep=set(_files(row['chosen'])) if row['chosen'] is not None else None
    files=[{'path':f['path'],'size':f['size'],'chosen':keep is None or f['path'] in keep,
            'shown':bool(localfiles.classify(f['path'],known_only=True))} for f in _files(row['files'])]
    files.sort(key=lambda f:_path_order(f['path']))        # the provider's own order means nothing to a reader
    return {'name':row['name'] or info_hash,'category':row['category'],'awaiting':bool(row['awaiting_choice']) and row['state']=='ready',
            # a finished pack of which some files were left out: more of it can be asked for
            'more':row['state']=='completed' and any(not f['chosen'] for f in files),'files':files}


async def choose(conn,info_hash,paths):
    """Say which files of a waiting pack are fetched. Only before the fetch has begun."""
    if not isinstance(info_hash,str) or not _HASH.fullmatch(info_hash): raise ValueError('invalid hash')
    if not isinstance(paths,list) or not paths or len(paths)>10_000 or any(not isinstance(p,str) for p in paths):
        raise ValueError('nothing chosen')
    async with conn.transaction():
        row=await conn.fetchrow('''SELECT files,category FROM debrid_jobs WHERE info_hash=$1 AND state='ready'
            AND awaiting_choice FOR UPDATE''',info_hash)
        if not row or not root_of(row['category']): return False
        size={f['path']:f['size'] for f in _files(row['files'])}
        keep=list(dict.fromkeys(paths))
        if any(p not in size for p in keep): raise ValueError('not a file of this pack')
        await conn.execute('''UPDATE debrid_jobs SET chosen=$2::jsonb,total_bytes=$3,completed_bytes=0,awaiting_choice=false,
            retry_after=NULL,updated_at=now() WHERE info_hash=$1''',info_hash,json.dumps(keep),sum(size[p] for p in keep))
    return True


async def more(conn,info_hash,paths):
    """Ask for further files of a pack that is finished. What is already on the disk is not fetched again."""
    if not isinstance(info_hash,str) or not _HASH.fullmatch(info_hash): raise ValueError('invalid hash')
    if not isinstance(paths,list) or not paths or len(paths)>10_000 or any(not isinstance(p,str) for p in paths):
        raise ValueError('nothing chosen')
    async with conn.transaction():
        row=await conn.fetchrow("""SELECT files,chosen,category FROM debrid_jobs WHERE info_hash=$1 AND state='completed'
            AND files IS NOT NULL AND provider_id IS NOT NULL FOR UPDATE""",info_hash)
        if not row or not root_of(row['category']): return False
        size={f['path']:f['size'] for f in _files(row['files'])}
        have=_files(row['chosen']) if row['chosen'] is not None else list(size)
        new=[p for p in dict.fromkeys(paths) if p not in set(have)]
        if any(p not in size for p in new): raise ValueError('not a file of this pack')
        if not new: return False
        await conn.execute("""UPDATE debrid_jobs SET fetched=$2::jsonb,chosen=$3::jsonb,total_bytes=$4,completed_bytes=0,
            state='ready',in_library=false,attempts=0,retry_after=NULL,finished_at=NULL,updated_at=now() WHERE info_hash=$1""",
            info_hash,json.dumps(have),json.dumps(have+new),sum(size[p] for p in new))
    return True


def to_fetch(job):
    """The paths a claimed job still has to fetch, or None for all of them."""
    keep=chosen_of(job)
    value=job.get('fetched') if hasattr(job,'get') else None
    if keep is None or value is None: return keep
    return keep-set(_files(value))


def chosen_of(job):
    """The paths a claimed job may fetch, or None for all of them."""
    value=job.get('chosen') if hasattr(job,'get') else None
    if value is None: return None
    return set(_files(value))


async def unshelved(conn,limit=5):
    return await conn.fetch('''SELECT info_hash,name,category,chosen FROM debrid_jobs WHERE state='completed'
        AND NOT in_library AND category=ANY($1::text[]) ORDER BY finished_at LIMIT $2''',list(CATEGORIES),limit)


async def shelved(conn,info_hash):
    await conn.execute("UPDATE debrid_jobs SET in_library=true WHERE info_hash=$1 AND state='completed'",info_hash)
