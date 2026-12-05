"""Client-side validation of the optional bounded registry presence API."""
import base64
import binascii

MAX_ENTRIES = 5000


def decode(result, count):
    if (not isinstance(result, dict) or result.get('status') != 'ok'
            or type(result.get('version')) is not int or result['version'] != 1
            or type(result.get('count')) is not int or result['count'] != count
            or not 0 <= count <= MAX_ENTRIES or not isinstance(result.get('present'), str)):
        raise ValueError('invalid presence response')
    try:
        bits = base64.b64decode(result['present'], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('invalid presence bitmap') from None
    if len(bits) != (count + 7) // 8 or (count % 8 and bits and bits[-1] >> (count % 8)):
        raise ValueError('invalid presence bitmap length or padding')
    return [bool(bits[i // 8] & (1 << (i % 8))) for i in range(count)]


async def check(post, instance, entries):
    if not instance or len(entries) > MAX_ENTRIES:
        raise ValueError('invalid presence request')
    result = await post('/api/v1/resources/presence-v1',
                        {'instance_uuid': instance, 'entries': entries})
    return decode(result, len(entries))


def partition(rows, flags):
    """Only confirmed positions are skipped; absent/bad answers send all rows."""
    if flags is None:
        return list(rows), []
    if len(flags) != len(rows) or any(type(flag) is not bool for flag in flags):
        raise ValueError('invalid flags')
    return ([row for row, present in zip(rows, flags) if not present],
            [row['id'] for row, present in zip(rows, flags) if present])
