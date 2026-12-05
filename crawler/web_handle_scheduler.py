"""Schedule quiet Telegram handle resolution for web-preview channels."""

async def claim(conn, channel_id):
    """Claim at most one attempt per channel per day, without joining it."""
    return bool(await conn.fetchval('''UPDATE channels SET web_handle_attempt_at=now()
        WHERE id=$1 AND subscribed=TRUE AND NOT handle_known
          AND NOT COALESCE(deep_backfilled,FALSE)
          AND (web_handle_attempt_at IS NULL OR web_handle_attempt_at < now()-interval '1 day')
        RETURNING TRUE''',channel_id))
