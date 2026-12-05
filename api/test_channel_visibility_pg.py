import ast,asyncio,asyncpg,os
from pathlib import Path
source=Path(os.environ.get('TGARR_TEST_API_MAIN',Path(__file__).with_name('main.py'))).read_text(encoding='utf8')
tree=ast.parse(source)
nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('_channel_visible','_pub_m')]
ns={'_signed_in':lambda:True}
exec(compile(ast.Module(body=nodes,type_ignores=[]),'staged_api_main.py','exec'),ns)
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE channels(id int,username text,local_root text,subscribed bool,is_joined bool,
    unfollowed_at timestamptz,telegram_left_at timestamptz,hidden bool DEFAULT false,dead_at timestamptz);
    CREATE TEMP TABLE messages(id int,channel_id int);
    INSERT INTO channels(id,username,local_root,subscribed,is_joined,unfollowed_at,telegram_left_at) VALUES
    (1,'left',NULL,false,false,NULL,now()),(2,'unfollowed',NULL,false,false,now(),NULL),
    (3,'refollowed',NULL,true,false,now(),now()),(4,'joined',NULL,false,true,now(),now()),
    (5,NULL,'/local',false,false,now(),now()),(6,NULL,NULL,false,false,now(),now()),
    (7,'historic',NULL,false,false,NULL,NULL),
    (8,'hidden',NULL,false,false,NULL,NULL),(9,'dead',NULL,false,false,NULL,NULL);
    UPDATE channels SET hidden=true WHERE id=8; UPDATE channels SET dead_at=now() WHERE id=9;
    INSERT INTO messages SELECT id,id FROM channels''')
  visible=ns['_channel_visible']('c')
  ids=await c.fetch(f'SELECT c.id FROM channels c WHERE {visible} ORDER BY c.id')
  assert [r['id'] for r in ids]==[3,4,5,6,7]
  ids=await c.fetch('SELECT m.id FROM messages m WHERE true '+ns['_pub_m']()+' ORDER BY m.id')
  assert [r['id'] for r in ids]==[3,4,5,6,7]
  ns['_signed_in']=lambda:False
  ids=await c.fetch('SELECT m.id FROM messages m WHERE true '+ns['_pub_m']()+' ORDER BY m.id')
  assert [r['id'] for r in ids]==[3,4,5,7]
  print('PASS: removed channels hidden, rejoined, refollowed, local and personal sources retained')
 finally: await c.close()
asyncio.run(main())
