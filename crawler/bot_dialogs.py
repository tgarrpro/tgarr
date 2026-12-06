"""Account-local Telegram bot dialogs; never published as global evidence."""
import re

def normalise(bot_id, username, title):
    if type(bot_id) is not int or not 0 < bot_id < 2**63:
        return None
    username = username if isinstance(username, str) and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,31}',username) else None
    title = title if isinstance(title, str) and title else (username or 'Bot')
    return bot_id, username, title[:256]


async def collect(dialogs):
    """Enumerate both folders completely before allowing removals."""
    member=set(); bots=[]; complete=True
    for archived in (False,True):
        try:
            async for d in dialogs(from_archive=True) if archived else dialogs():
                chat=getattr(d,'chat',None)
                kind=getattr(getattr(chat,'type',None),'name',None)
                if kind in ('CHANNEL','SUPERGROUP','GROUP'): member.add(chat.id)
                elif kind=='BOT':
                    bot=normalise(chat.id,getattr(chat,'username',None),
                                  getattr(chat,'first_name',None) or getattr(chat,'title',None))
                    if bot: bots.append(bot)
        except Exception:
            complete=False
            break
    return member,bots,complete


async def reconcile(conn, account_id, dialogs, complete):
    if type(account_id) is not int or not 0 < account_id < 2**63:
        raise ValueError('invalid account')
    unique = {x[0]: x for x in dialogs if x is not None}
    async with conn.transaction():
        if unique:
            await conn.executemany('''INSERT INTO bot_account_dialogs(account_id,bot_id,username,title)
                VALUES($1,$2,$3,$4) ON CONFLICT(account_id,bot_id) DO UPDATE
                SET username=EXCLUDED.username,title=EXCLUDED.title,updated_at=now()''',
                [(account_id,*v) for v in unique.values()])
        await conn.execute('''INSERT INTO bot_index_bots(bot_id,username,title,verified,health,verification_scope)
            SELECT d.bot_id,lower(d.username),d.title,true,'live','local' FROM bot_account_dialogs d
            WHERE d.account_id=$1 AND d.username IS NOT NULL
            ON CONFLICT(bot_id) DO NOTHING''',account_id)
        await conn.execute('''INSERT INTO bot_index_bot_aliases(alias,bot_id)
            SELECT lower(d.username),d.bot_id FROM bot_account_dialogs d JOIN bot_index_bots b ON b.bot_id=d.bot_id
            WHERE d.account_id=$1 AND d.username IS NOT NULL AND b.verified AND b.health='live'
              AND lower(b.username)=lower(d.username)
            ON CONFLICT(alias) DO NOTHING''',account_id)
        if complete:
            await conn.execute('DELETE FROM bot_account_dialogs WHERE account_id=$1 AND bot_id<>ALL($2::bigint[])',
                               account_id,list(unique))
            await conn.execute('''DELETE FROM bot_index_subscriptions WHERE account_id=$1 AND dialog_managed
                AND bot_id<>ALL($2::bigint[])''',account_id,list(unique))
            # a bot that left the chat list starts afresh if it ever comes back
            await conn.execute('DELETE FROM bot_index_unsubscribed WHERE account_id=$1 AND bot_id<>ALL($2::bigint[])',
                               account_id,list(unique))
            await conn.execute('''DELETE FROM bot_index_bots b WHERE b.verification_scope='local'
                AND NOT EXISTS(SELECT 1 FROM bot_account_dialogs d WHERE d.bot_id=b.bot_id)
                AND NOT EXISTS(SELECT 1 FROM bot_index_subscriptions s WHERE s.bot_id=b.bot_id)''')
        await conn.execute('''INSERT INTO bot_index_subscriptions(account_id,bot_id,dialog_managed)
            SELECT d.account_id,d.bot_id,true FROM bot_account_dialogs d
            JOIN bot_index_bots b ON b.bot_id=d.bot_id AND b.verified AND b.health='live'
            WHERE d.account_id=$1
              AND NOT EXISTS(SELECT 1 FROM bot_index_unsubscribed u WHERE u.account_id=d.account_id AND u.bot_id=d.bot_id)
            ON CONFLICT(account_id,bot_id) DO NOTHING''',account_id)
