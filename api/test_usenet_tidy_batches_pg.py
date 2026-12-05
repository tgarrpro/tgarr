import ast,asyncio,asyncpg,logging,os
from pathlib import Path
from types import SimpleNamespace
source=Path(os.environ.get('TGARR_TEST_API_MAIN',Path(__file__).with_name('main.py'))).read_text(encoding='utf8');tree=ast.parse(source)
func=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='_usenet_tidy')
class Pool:
 def __init__(self,c): self.c=c
 def acquire(self): return self
 async def __aenter__(self): return self.c
 async def __aexit__(self,*args): pass
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE usenet_cards(id text PRIMARY KEY,name text,grp text,audience text);
   INSERT INTO usenet_cards SELECT lpad(i::text,4,'0'),'ordinary','group','sfw' FROM generate_series(1,600) i;
   INSERT INTO usenet_cards VALUES ('0601','adult title','group','sfw'),('0602','blocked title','group','sfw'),('0603','adult minor title','group','sfw');''')
  rules=SimpleNamespace(ADULT_NAME_SQL='adult',ADULT_GROUP_SQL='adultgroup',FORBIDDEN_SQL='blocked',GROUP_FORBIDDEN_SQL='blockedgroup',MINOR_SQL='minor')
  ns={'db_pool':Pool(c),'usenet_rules':rules,'asyncio':asyncio,'logging':logging}
  exec(compile(ast.Module(body=[func],type_ignores=[]),'api_main.py','exec'),ns)
  result=await ns['_usenet_tidy']()
  assert result=={'labelled_adult':2,'deleted':2},result
  assert await c.fetchval('SELECT count(*) FROM usenet_cards')==601
  assert await c.fetchval("SELECT audience FROM usenet_cards WHERE id='0601'")=='nsfw'
  assert await ns['_usenet_tidy']()=={'labelled_adult':0,'deleted':0}
  print('PASS: bounded primary-key batches, adult labelling, forbidden cleanup and repeat')
 finally: await c.close()
asyncio.run(main())
