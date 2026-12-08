"""First contact with a followed bot that tgarr has no links for.

Resource bots each work their own way: some answer a link from a channel with a file, some are
searched inside their chat, some show a menu. A bot the account follows but for which no link is
known, and which the account began to talk to within the last day, is sent "/start" once, and the form of its answer is kept on this machine: its text, the
labels of its buttons and where they lead. That says how the bot works before anything is built
for it. Nothing here is indexed: tgarr indexes Telegram files only.
"""
import asyncio
import json
import time

import bot_media

SCHEMA = '''
CREATE TABLE IF NOT EXISTS bot_first_contact (
 account_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,asked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 answered BOOLEAN NOT NULL DEFAULT false,kind TEXT,messages INTEGER NOT NULL DEFAULT 0,
 text TEXT NOT NULL DEFAULT '',buttons JSONB NOT NULL DEFAULT '[]',
 PRIMARY KEY(account_id,bot_id)
);
'''
WAIT_SECONDS = 12
GAP_SECONDS = 600                 # one first contact at most every ten minutes
_last = [0.0]


def describe(messages):
    """The text and buttons of what the bot sent, cut to a size worth keeping."""
    ordered = sorted(messages, key=lambda m: getattr(m, 'id', 0))
    text = '\n'.join(' '.join(str(getattr(m, 'text', None) or getattr(m, 'caption', None) or '').split())
                     for m in ordered)[:1500]
    buttons = []
    for m in ordered:
        markup = getattr(m, 'reply_markup', None)
        for row in (getattr(markup, 'inline_keyboard', None) or getattr(markup, 'keyboard', None) or []):
            for button in row or []:
                label = button if isinstance(button, str) else getattr(button, 'text', None)
                url = None if isinstance(button, str) else getattr(button, 'url', None)
                entry = {'text': ' '.join(str(label or '').split())[:60]}
                if url:
                    entry['url'] = str(url)[:200]
                elif not isinstance(button, str) and getattr(button, 'callback_data', None) is not None:
                    entry['action'] = True
                if len(buttons) < 40:
                    buttons.append(entry)
    files = sum(1 for m in ordered if bot_media._media(m) is not None)
    shape = bot_media.answer_shape([m for m in ordered if bot_media._media(m) is None], files=files if files > 1 else 0)
    kind = 'file' if files == 1 and len(ordered) == 1 else shape['kind']
    return {'kind': kind, 'messages': len(ordered), 'text': text, 'buttons': buttons}


async def probe_once(pool, client, limited_call, account, log=None):
    """Ask one followed bot without any known link how it works. True when a bot was asked."""
    if time.monotonic() - _last[0] < GAP_SECONDS:
        return False
    async with pool.acquire() as conn:
        bot = await conn.fetchval('''SELECT b.bot_id FROM bot_index_subscriptions s
            JOIN bot_index_bots b ON b.bot_id=s.bot_id AND b.verified AND b.health='live'
            WHERE s.account_id=$1
              -- Only a bot the account began to talk to within the last day: that is someone
              -- wanting to use it now. Bots that were there before (BotFather, a company's own
              -- bot) are never written to; nor is anything on a new installation, where every
              -- bot looks new and they cannot be told apart.
              AND s.subscribed_at>now()-interval '24 hours' AND lower(b.username)<>'botfather'
              AND EXISTS(SELECT 1 FROM bot_index_subscriptions old WHERE old.account_id=s.account_id
                         AND old.subscribed_at<now()-interval '24 hours')
              AND NOT EXISTS(SELECT 1 FROM bot_first_contact f WHERE f.account_id=s.account_id AND f.bot_id=s.bot_id)
              AND NOT EXISTS(SELECT 1 FROM bot_index_origins o WHERE o.bot_id=s.bot_id)
              AND NOT EXISTS(SELECT 1 FROM bot_media_requests r WHERE r.account_id=s.account_id AND r.bot_id=s.bot_id)
            ORDER BY s.subscribed_at DESC LIMIT 1''', account)
        if bot is None:
            _last[0] = time.monotonic()
            return False
        # written before anything is sent: a bot is asked once, whatever happens next
        await conn.execute('INSERT INTO bot_first_contact(account_id,bot_id) VALUES($1,$2) ON CONFLICT DO NOTHING',
                           account, bot)
    _last[0] = time.monotonic()
    sent = await asyncio.wait_for(limited_call('bot_start', lambda: client.send_message(bot, '/start'),
                                               wait=False, user=True), timeout=20)
    sent_id = getattr(sent, 'id', None)
    if type(sent_id) is not int or sent_id <= 0:
        return True
    found = []
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(2)
        try:
            recent = await asyncio.wait_for(limited_call('get_chat_history', lambda: bot_media._recent_history(client, bot),
                                                         wait=False, user=True), timeout=8)
        except Exception:
            continue
        now = [m for m in recent if getattr(m, 'id', 0) > sent_id
               and getattr(getattr(m, 'from_user', None), 'id', None) == bot]
        if now and len(now) == len(found):
            break                                    # nothing more came in the last two seconds
        found = now
    what = describe(found)
    async with pool.acquire() as conn:
        await conn.execute('''UPDATE bot_first_contact SET answered=$3,kind=$4,messages=$5,text=$6,buttons=$7::jsonb
            WHERE account_id=$1 AND bot_id=$2''', account, bot, bool(found), what['kind'], what['messages'], what['text'],
                           json.dumps(what['buttons'], ensure_ascii=False))
    if log is not None:
        log.info('[bot-probe] a followed bot without links answered /start: kind=%s messages=%d buttons=%d',
                 what['kind'], what['messages'], len(what['buttons']))
    return True
