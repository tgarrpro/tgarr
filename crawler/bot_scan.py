"""Pure snapshot bookkeeping for bot search adapters.

The Telegram transport and database are deliberately outside this module.
Completion means only that this source's visible history was exhausted.
"""
from dataclasses import dataclass

WINDOW_CAP = 10000


@dataclass(frozen=True)
class Snapshot:
    upper_id: int
    before_id: int
    seen: int = 0
    status: str = 'running'


def advance(state, message_ids, exhausted=False):
    """Consume one descending page within the frozen snapshot.

    A caller must checkpoint this result atomically with its entries. Empty
    pages do not imply completion unless the transport establishes exhaustion.
    """
    if state.status not in ('running', 'partial') or state.upper_id <= 0 or state.before_id <= 0:
        raise ValueError('invalid or finished snapshot')
    if any(type(i) is not int for i in message_ids):
        raise ValueError('message ids must be integers')
    ids = list(message_ids)
    if len(ids) != len(set(ids)) or any(i <= 0 or i > state.upper_id or i >= state.before_id for i in ids):
        raise ValueError('page exceeds snapshot or repeats cursor')
    if ids != sorted(ids, reverse=True):
        raise ValueError('page is not descending')
    if not ids and not exhausted:
        return Snapshot(state.upper_id, state.before_id, state.seen, 'partial')
    return Snapshot(state.upper_id, min(ids) if ids else state.before_id,
                    state.seen + len(ids), 'complete' if exhausted else 'running')


def next_window(window_seen, boundary_second, before_id, previous_max_date=0):
    """Resume at a capped window's boundary; None means no safe progress.

    Telegram's max_date is exclusive, so +1 includes the entire boundary
    second. Keep the message-ID boundary to exclude already saved messages.
    A dense single-second window can still exceed the cap; do not pretend it
    is complete or loop when the date cannot move backwards.
    """
    values = (window_seen, boundary_second, before_id, previous_max_date)
    if any(type(x) is not int for x in values):
        raise ValueError('invalid window')
    if window_seen < WINDOW_CAP or boundary_second <= 0 or before_id <= 0 or previous_max_date < 0:
        return None
    new_max_date = boundary_second + 1
    if new_max_date >= 2**31 or (previous_max_date and new_max_date >= previous_max_date):
        return None
    return {'max_date': new_max_date, 'before_id': before_id}


def next_window_after_gap(window_seen, boundary_second, before_id, previous_max_date=0):
    """Try an older date window after an unexplained empty page.

    Telegram can stop just short of its nominal 10,000-result limit. Preserve
    the ID boundary and include the full boundary second; require the date
    bound to move strictly backwards so a persistent gap cannot loop.
    """
    values=(window_seen,boundary_second,before_id,previous_max_date)
    if any(type(value) is not int for value in values):raise ValueError('invalid window')
    if window_seen<=0 or boundary_second<=0 or before_id<=0 or previous_max_date<0:return None
    new_max_date=boundary_second+1
    if new_max_date>=2**31 or (previous_max_date and new_max_date>=previous_max_date):return None
    return {'max_date':new_max_date,'before_id':before_id}
