"""Restart-safe and staggered registry directory polling policy."""
import hashlib
import math


def initial_delay(instance,interval,last,has_items,now):
    if not isinstance(instance,str) or not instance or type(interval) is not int or interval<60:
        raise ValueError('invalid cadence')
    if not isinstance(now,(int,float)) or isinstance(now,bool) or not math.isfinite(now) or now<=0:
        raise ValueError('invalid time')
    offset=int(hashlib.sha256(instance.encode()).hexdigest(),16)%interval
    try: previous=float(last)
    except (TypeError,ValueError,OverflowError): previous=0
    if math.isfinite(previous) and 0<previous<=now+300:
        return max(0,interval-max(0,now-previous))+(offset%3600)
    return offset if has_items else min(offset,600)
