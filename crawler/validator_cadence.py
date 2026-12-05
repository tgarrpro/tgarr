"""Spread low-priority seed validation across installations."""
import hashlib

def initial_delay(instance,interval):
    if not isinstance(instance,str) or not instance or type(interval) is not int or interval<3600:
        raise ValueError('invalid cadence')
    return 180+int.from_bytes(hashlib.sha256(instance.encode('utf8')).digest()[:8],'big')%interval
