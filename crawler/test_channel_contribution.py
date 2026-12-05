import unittest
from datetime import datetime, timezone
from channel_contribution import fingerprint, select_due, MAX_CHANNELS


class ChannelContributions(unittest.TestCase):
    def test_change_coalesced_then_weekly_refresh(self):
        now = 2_000_000
        a, b, c = ({'username':'a','title':'new'}, {'username':'b','title':'same'}, {'username':'c','title':'new'})
        state = {'a':{'fingerprint':fingerprint({'username':'a','title':'old'}), 'last_sent_at':datetime.fromtimestamp(now-100,timezone.utc)},
                 'b':{'fingerprint':fingerprint(b), 'last_sent_at':datetime.fromtimestamp(now-8*86400,timezone.utc)},
                 'c':{'fingerprint':fingerprint({'username':'c','title':'old'}), 'last_sent_at':datetime.fromtimestamp(now-2*86400,timezone.utc)}}
        self.assertEqual([x[0]['username'] for x in select_due([a,b,c,{'username':'d'}],state,now)], ['d','b','c'])

    def test_batch_never_exceeds_server_limit(self):
        rows = [{'username':str(i)} for i in range(800)]
        self.assertEqual(len(select_due(rows, {}, 1)), MAX_CHANNELS)

    def test_rejection_is_deferred_unless_changed(self):
        now = 2_000_000
        channel = {'username':'a', 'title':'old'}
        state = {'a':{'fingerprint':fingerprint(channel),
                      'last_sent_at':datetime.fromtimestamp(now-2*86400,timezone.utc),
                      'retry_after':datetime.fromtimestamp(now+86400,timezone.utc)}}
        self.assertEqual(select_due([channel], state, now), [])
        self.assertEqual(len(select_due([{'username':'a','title':'new'}], state, now)), 1)


if __name__ == '__main__': unittest.main()
