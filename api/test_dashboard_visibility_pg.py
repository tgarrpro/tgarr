import ast,asyncio,asyncpg,os
from pathlib import Path
source=Path(os.environ.get('TGARR_TEST_API_MAIN',Path(__file__).with_name('main.py'))).read_text(encoding='utf8')
tree=ast.parse(source); fn=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='root');fn.decorator_list=[];fn.args.args[0].annotation=None;fn.args.args[1].annotation=None;fn.args.defaults=[ast.Constant(value=None)]
class Pool:
 def __init__(self,c): self.c=c
 def acquire(self): return self
 async def __aenter__(self): return self.c
 async def __aexit__(self,*args): pass
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE channels(id int,local_root text,username text,hidden bool,dead_at timestamptz,subscribed bool,is_joined bool,unfollowed_at timestamptz,telegram_left_at timestamptz);
   CREATE TEMP TABLE messages(id int,channel_id int,media_type text,file_name text);
   CREATE TEMP TABLE releases(primary_msg_id int);
   CREATE TEMP TABLE downloads(status text);
   INSERT INTO channels VALUES (1,NULL,'active',false,NULL,true,false,NULL,NULL),(2,NULL,'left',false,NULL,false,false,now(),NULL),(3,NULL,'hidden',true,NULL,true,false,NULL,NULL),(4,NULL,'dead',false,now(),true,false,NULL,NULL);
   INSERT INTO messages VALUES (1,1,'video','one.mkv'),(2,2,'video','two.mkv'),(3,3,'video','three.mkv'),(4,4,'video','four.mkv');
   INSERT INTO releases VALUES (1),(2),(3),(4),(NULL);''')
  visible="(v.local_root IS NOT NULL OR (NOT COALESCE(v.hidden,FALSE) AND v.dead_at IS NULL AND (v.username IS NULL OR COALESCE(v.subscribed,FALSE) OR COALESCE(v.is_joined,FALSE) OR (v.unfollowed_at IS NULL AND v.telegram_left_at IS NULL))))"
  ns={'db_pool':Pool(c),'_GOING':'(SELECT v.id FROM channels v WHERE NOT '+visible+')','_book_sql':lambda:"file_name ~* '\\.pdf$'",'TGARR_VERSION':'test','login':type('L',(),{'session_exists':staticmethod(lambda:True)}),'_is_revoked':lambda:False}
  exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),'api_main.py','exec'),ns)
  signature_sql="SELECT md5(COALESCE(string_agg(id::text, ',' ORDER BY id), '')) FROM channels WHERE id IN "+ns['_GOING']
  before=await c.fetchval(signature_sql)
  await c.execute("UPDATE channels SET hidden=true WHERE id=1")
  assert before!=await c.fetchval(signature_sql)
  await c.execute("UPDATE channels SET hidden=false WHERE id=1")
  result=await ns['root'](None,None)
  assert result['channels']==1 and result['messages']==1 and result['videos']==1 and result['releases']==2,result
  print('PASS: dashboard counts hide exited, hidden and dead sources; non-channel release retained')
 finally: await c.close()
asyncio.run(main())
