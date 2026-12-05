"""Scan and atomically save one verified public group/sender search page.

This is a page primitive, not a scheduler: callers must hold a work lease,
resolve and verify both peers, and manage bounded date-window traversal.
An empty Telegram result is not by itself proof of snapshot completeness.
"""
import bot_fetch
import bot_index
import bot_links
from datetime import datetime, timezone


async def scan_page(conn, client, limited_call, account_id, chat_id, sender_id,
                    chat_peer, sender_peer, before_id, aliases, max_date=0, window_seen=None, exhausted=False,
                    fetch=bot_fetch.search_page, save=bot_index.save_page):
    if (type(account_id) is not int or not 0 < account_id < 2**63
            or type(chat_id) is not int or not -(2**63) < chat_id < 0
            or type(sender_id) is not int or not 0 < sender_id < 2**63):
        raise ValueError('invalid public source identity')
    if not isinstance(aliases, dict) or not aliases:
        raise ValueError('verified bot aliases required')
    allowed = {}
    for alias, bot_id in aliases.items():
        if (not isinstance(alias, str) or not bot_index._ALIAS.fullmatch(alias)
                or type(bot_id) is not int or not 0 < bot_id < 2**63):
            raise ValueError('invalid verified alias')
        allowed[alias] = bot_id
    messages, total = await fetch(client, limited_call, chat_peer, sender_peer, before_id, max_date=max_date)
    if not isinstance(messages, (list, tuple)) or len(messages) > bot_fetch.MAX_PAGE:
        raise ValueError('invalid search page')
    if total is not None and (type(total) is not int or total < 0):
        raise ValueError('invalid reported count')
    ids, entries, candidates, pending_entries = [], [], set(), []
    for msg in messages:
        mid = getattr(msg, 'id', None)
        if type(mid) is not int or mid <= 0:
            raise ValueError('invalid source message')
        if (getattr(getattr(msg, 'chat', None), 'id', None) != chat_id
                or getattr(getattr(msg, 'from_user', None), 'id', None) != sender_id):
            raise ValueError('search returned a different source')
        ids.append(mid)
        # Discover/promote only messages that actually contain a bot resource
        # deep link. Plain advertisements and bot navigation do not enter queues.
        verified_entries = bot_links.extract_message(msg, allowed)
        candidate_entries = bot_links.candidate_entries_from_message(msg, allowed)
        if verified_entries or candidate_entries:
            for entry in verified_entries:
                title = entry['title'].strip()
                if title and len(title) <= 300:
                    entries.append({'bot_id':entry['bot_id'], 'start':entry['start'],
                                    'title':title, 'message_id':mid,'posted_at':getattr(msg,'date',None)})
            candidates.update(set(bot_links.candidate_names_from_message(msg)) - allowed.keys())
            for entry in candidate_entries:
                pending_entries.append({**entry, 'message_id':mid,'posted_at':getattr(msg,'date',None)})
    # save_page checks descending IDs, frozen upper bound and stale workers in
    # the same transaction as resource and candidate writes.
    extra = {}
    if window_seen is not None:
        boundary = 0
        if messages:
            date = getattr(messages[-1], 'date', None)
            if not isinstance(date, datetime):
                raise ValueError('missing message date')
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            boundary = int(date.timestamp())
        extra['window'] = {'max_date':max_date, 'seen':window_seen, 'boundary_second':boundary}
    if type(exhausted) is not bool or (exhausted and messages):
        raise ValueError('invalid exhaustion evidence')
    checkpoint = await save(conn, account_id, chat_id, sender_id, before_id,
                            ids, entries, exhausted=exhausted, candidates=sorted(candidates),
                            pending_entries=pending_entries, **extra)
    return checkpoint, total
