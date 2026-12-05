import ast,asyncio,asyncpg,os,re
from pathlib import Path
import bot_direct_local

async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('CREATE TEMP TABLE bot_media_requests (LIKE public.bot_media_requests INCLUDING ALL)')
  await c.execute('ALTER TABLE bot_media_requests ADD COLUMN IF NOT EXISTS direct_origin boolean NOT NULL DEFAULT false')
  count=0
  for file in ('bot_media_jobs.py','bot_media_download.py','bot_arr.py','bot_release_catalog.py','bot_catalog.py','bot_media_api.py'):
   here=Path(__file__).resolve().parent
   path=here/file
   if not path.exists(): path=here.parent/'crawler'/file
   tree=ast.parse(path.read_text(encoding='utf8'))
   for node in ast.walk(tree):
    if not isinstance(node,ast.JoinedStr) or 'bot_direct_local.' not in ast.unparse(node): continue
    sql=eval(compile(ast.Expression(node),file,'eval'),{'bot_direct_local':bot_direct_local})
    if not sql.lstrip().upper().startswith(('SELECT','UPDATE','INSERT','DELETE','WITH')): continue
    params=max((int(n) for n in re.findall(r'\$(\d+)',sql)),default=0)
    try: await c.fetch('EXPLAIN '+sql,*([None]*params))
    except Exception as e: raise RuntimeError(file+' SQL line '+str(node.lineno)+' '+type(e).__name__+': '+str(e)) from e
    count+=1
  assert count>=10,count
  print('PASS: planned',count,'direct/public provenance SQL statements on PostgreSQL')
 finally: await c.close()
asyncio.run(main())
