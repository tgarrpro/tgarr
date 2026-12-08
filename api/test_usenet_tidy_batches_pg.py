import ast,asyncio,asyncpg,hashlib,logging,os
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
  await c.execute('''CREATE TEMP TABLE config(key text PRIMARY KEY,value text);
   CREATE TEMP TABLE usenet_cards(id text PRIMARY KEY,name text,grp text,audience text);
   INSERT INTO usenet_cards SELECT lpad(i::text,4,'0'),'ordinary','group','sfw' FROM generate_series(1,600) i;
   INSERT INTO usenet_cards VALUES ('0601','adult title','group','sfw'),('0602','blocked title','group','sfw'),('0603','adult minor title','group','sfw');''')
  rules=SimpleNamespace(ADULT_NAME_SQL='adult',ADULT_GROUP_SQL='adultgroup',FORBIDDEN_SQL='blocked',GROUP_FORBIDDEN_SQL='blockedgroup',MINOR_SQL='minor')
  ns={'db_pool':Pool(c),'usenet_rules':rules,'asyncio':asyncio,'logging':logging,'hashlib':hashlib}
  exec(compile(ast.Module(body=[func],type_ignores=[]),'api_main.py','exec'),ns)
  result=await ns['_usenet_tidy']()
  assert result=={'labelled_adult':2,'deleted':2},result
  assert await c.fetchval('SELECT count(*) FROM usenet_cards')==601
  assert await c.fetchval("SELECT audience FROM usenet_cards WHERE id='0601'")=='nsfw'
  assert await ns['_usenet_tidy']()=={'labelled_adult':0,'deleted':0}
  # the same rules again: the index is not gone through a second time
  assert (await c.fetchval("SELECT value FROM config WHERE key='usenet_tidy'")).endswith('|done')
  await c.execute("INSERT INTO usenet_cards VALUES ('0700','blocked later','group','sfw')")
  assert await ns['_usenet_tidy']()=={'labelled_adult':0,'deleted':0} and await c.fetchval('SELECT count(*) FROM usenet_cards')==602
  # changed rules: gone through once more, and a pass that was cut short goes on where it stopped
  rules.FORBIDDEN_SQL='blocked|ordinary-no-such'
  assert await ns['_usenet_tidy']()=={'labelled_adult':0,'deleted':1}
  rules.MINOR_SQL='other'; first=hashlib.sha1(" # ".join(('adult','adultgroup','blocked|ordinary-no-such','blockedgroup','other')).encode()).hexdigest()[:16]
  await c.execute("INSERT INTO usenet_cards VALUES ('0100x','blocked behind the mark','group','sfw'),('0800','blocked ahead','group','sfw')")
  await c.execute("UPDATE config SET value=$1 WHERE key='usenet_tidy'",first+'|>0500')
  assert await ns['_usenet_tidy']()=={'labelled_adult':0,'deleted':1}
  assert await c.fetchval("SELECT count(*) FROM usenet_cards WHERE id IN ('0100x','0800')")==1
  print('PASS: bounded primary-key batches, adult labelling, forbidden cleanup and repeat')
 finally: await c.close()
asyncio.run(main())
