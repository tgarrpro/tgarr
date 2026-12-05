import ast,asyncio,asyncpg,os
from pathlib import Path
path=Path(os.environ.get('TGARR_TEST_CRAWLER_MAIN',Path(__file__).with_name('main.py')))
tree=ast.parse(path.read_text(encoding='utf8'))
nodes=[n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='_record_confirmed_resources']
nodes += [n for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('_UNFOLLOW_PICK_SQL','_UNFOLLOW_CLEARABLE_SQL') for t in n.targets)]
ns={}; exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),ns)
async def main():
 c=await asyncpg.connect(os.environ['DB_DSN'])
 try:
  await c.execute('''CREATE TEMP TABLE channels(id bigint,username text,title text,local_root text,is_joined bool,subscribed bool,
    unfollowed_at timestamptz,telegram_left_at timestamptz,purged_at timestamptz,category text);
    CREATE TEMP TABLE messages(id bigint,channel_id bigint,tg_message_id bigint,file_unique_id text,media_type text,
    contributed_at timestamptz,cleanup_confirmed_at timestamptz,cleanup_confirmation text,local_path text);
    CREATE TEMP TABLE favorites(msg_id bigint);
    INSERT INTO channels VALUES(1,'public','test',NULL,false,false,NULL,now(),NULL,''),
     (2,'followed','test',NULL,false,true,now(),NULL,NULL,'');
    INSERT INTO messages VALUES(11,1,1,'uid1','video',now(),NULL,NULL,NULL),
      (12,1,2,'uid2','video',NULL,NULL,NULL,NULL),(13,1,3,'uid3','photo',NULL,NULL,NULL,NULL),
      (14,1,4,'uid4','video',NULL,NULL,NULL,'/saved');
    INSERT INTO favorites VALUES(14)''')
  rows=[{'id':11,'file_unique_id':'uid1','channel_username':'public','tg_message_id':1},
        {'id':12,'file_unique_id':'uid2','channel_username':'public','tg_message_id':2},
        {'id':14,'file_unique_id':'uid4','channel_username':'public','tg_message_id':4}]
  assert await c.fetchrow(ns['_UNFOLLOW_PICK_SQL']) is None
  await ns['_record_confirmed_resources'](c,rows,[11,14])
  assert await c.fetchrow(ns['_UNFOLLOW_PICK_SQL']) is None
  await ns['_record_confirmed_resources'](c,rows,[12])
  assert (await c.fetchrow(ns['_UNFOLLOW_PICK_SQL']))['id']==1
  assert [x['id'] for x in await c.fetch(ns['_UNFOLLOW_CLEARABLE_SQL'],1)]==[11,12]
  await c.execute("UPDATE messages SET file_unique_id='changed' WHERE id=12")
  assert await c.fetchrow(ns['_UNFOLLOW_PICK_SQL']) is None
  await ns['_record_confirmed_resources'](c,rows,[12])
  assert await c.fetchrow(ns['_UNFOLLOW_PICK_SQL']) is None
  await c.execute("UPDATE channels SET is_joined=true WHERE id=1")
  assert await c.fetchrow(ns['_UNFOLLOW_PICK_SQL']) is None
  print('PASS: exact location acknowledgement, all-resource gate, saved/photo retention and rejoin')
 finally: await c.close()
asyncio.run(main())
