"""Bots that are only in the account's own Telegram chats stay on this machine, and a bot
that was unfollowed stays unfollowed (real PostgreSQL)."""
import asyncio,asyncpg,os
import bot_dialogs,bot_identity_health,bot_resource_health,bot_group_health_client


async def main():
    c=await asyncpg.connect(os.environ['DB_DSN'])
    try:
        await c.execute('''
          CREATE TEMP TABLE config(key text primary key,value text,updated_at timestamptz default now());
          CREATE TEMP TABLE bot_account_dialogs(account_id bigint,bot_id bigint,username text,title text,
            updated_at timestamptz default now(),primary key(account_id,bot_id));
          CREATE TEMP TABLE bot_index_bots(bot_id bigint primary key,username text,title text,verified boolean default false,
            health text default 'live',verification_scope text not null default 'central');
          CREATE TEMP TABLE bot_index_bot_aliases(alias text primary key,bot_id bigint);
          CREATE TEMP TABLE bot_index_subscriptions(account_id bigint,bot_id bigint,dialog_managed boolean not null default false,
            primary key(account_id,bot_id));
          CREATE TEMP TABLE federation_upload_budget(utc_day date primary key,reserved_bytes bigint not null,
            bot_reserved_bytes bigint not null default 0);
          CREATE TEMP TABLE bot_index_unsubscribed(account_id bigint,bot_id bigint,created_at timestamptz default now(),
            primary key(account_id,bot_id));
        ''')
        class Ctx:
            async def __aenter__(self):return c
            async def __aexit__(self,*a):pass
        class Pool:
            def acquire(self):return Ctx()
        me=1001
        # one bot the registry lists, followed by hand; two that are only in the chat list
        await c.execute("INSERT INTO bot_index_bots(bot_id,username,title,verified,verification_scope) VALUES(50,'publicbot','Public',true,'central')")
        await c.execute('INSERT INTO bot_index_subscriptions(account_id,bot_id) VALUES($1,50)',me)
        chats=[(61,'mybankbot','My bank'),(62,'somebot','Some bot')]
        await bot_dialogs.reconcile(c,me,chats,True)
        subs=lambda:c.fetch('SELECT bot_id FROM bot_index_subscriptions WHERE account_id=$1 ORDER BY 1',me)
        assert [r['bot_id'] for r in await subs()]==[50,61,62]
        assert await c.fetchval("SELECT count(*) FROM bot_index_bots WHERE verification_scope='local'")==2

        # 1. nothing that asks the registry for work names a chat-list bot
        posted=[]
        async def post(path,body):
            posted.append((path,body));return {'status':'ok','tasks':[]}
        async def limited(*a,**k):raise AssertionError('no Telegram call is needed for an empty task list')
        for module in (bot_identity_health,bot_resource_health,bot_group_health_client):
            await module.verify_once(Pool(),None,limited,post,10*1024*1024,'install-uuid',account=me)
        assert len(posted)==3,posted
        for path,body in posted:
            assert body['bot_ids']==[50],(path,body)
        # with only chat-list bots there is nothing to ask at all
        await c.execute('DELETE FROM bot_index_subscriptions WHERE bot_id=50')
        posted.clear()
        for module in (bot_identity_health,bot_resource_health,bot_group_health_client):
            assert await module.verify_once(Pool(),None,limited,post,10*1024*1024,'install-uuid',account=me)==0
        assert posted==[]

        # 2. unfollowed stays unfollowed while the bot is still in the chat list
        await c.execute('DELETE FROM bot_index_subscriptions WHERE account_id=$1 AND bot_id=61',me)
        await c.execute('INSERT INTO bot_index_unsubscribed(account_id,bot_id) VALUES($1,61)',me)
        for _ in range(3):
            await bot_dialogs.reconcile(c,me,chats,True)
        assert [r['bot_id'] for r in await subs()]==[62]
        # another account on the same install is not affected
        await bot_dialogs.reconcile(c,2002,chats,True)
        assert await c.fetchval('SELECT count(*) FROM bot_index_subscriptions WHERE account_id=2002')==2
        # an incomplete look at the chat list forgets nothing
        await bot_dialogs.reconcile(c,me,[chats[1]],False)
        assert await c.fetchval('SELECT count(*) FROM bot_index_unsubscribed WHERE account_id=$1',me)==1
        # the bot leaves the chat list: the note goes; when it comes back it is followed as new
        await bot_dialogs.reconcile(c,me,[chats[1]],True)
        assert await c.fetchval('SELECT count(*) FROM bot_index_unsubscribed WHERE account_id=$1',me)==0
        await bot_dialogs.reconcile(c,me,chats,True)
        assert [r['bot_id'] for r in await subs()]==[61,62]
        print('PASS: chat-list bots are never named to the registry; an unfollowed bot stays unfollowed')
    finally:
        await c.close()

asyncio.run(main())
