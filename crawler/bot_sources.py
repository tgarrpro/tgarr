"""Select previously matched bot locations for one account's explicit request.

Matching works, editions and episodes belongs to the caller. Local failure
history is account scoped: it must never blacklist a location globally.
"""
import math

MAX_ATTEMPTS = 3


def select(candidates, now, limit=MAX_ATTEMPTS):
    if not isinstance(limit, int) or isinstance(limit, bool) or not 0 <= limit <= MAX_ATTEMPTS:
        raise ValueError('invalid attempt limit')
    if not isinstance(now, (int, float)) or not math.isfinite(now):
        raise ValueError('invalid time')
    best = {}
    for source in candidates:
        # A confirmed-dead bot, resource or location must never be tried.
        if any(source.get(key) == 'dead' for key in ('bot_status', 'resource_status', 'location_status')):
            continue
        bot_id, start = source.get('bot_id'), source.get('start')
        if type(bot_id) is not int or bot_id <= 0 or not isinstance(start, str) or not start:
            continue
        retry = source.get('retry_after') or 0
        success = source.get('success_at') or 0
        if (not isinstance(retry, (int, float)) or not math.isfinite(retry)
                or not isinstance(success, (int, float)) or not math.isfinite(success)
                or retry > now):
            continue
        # A future timestamp is not evidence of exceptional quality.
        success = min(success, now)
        key = (bot_id, start)
        if key not in best or success > best[key][0]:
            best[key] = (success, source)
    return [source for _, source in sorted(best.values(), key=lambda item: (-item[0], item[1]['bot_id'], item[1]['start']))[:limit]]
