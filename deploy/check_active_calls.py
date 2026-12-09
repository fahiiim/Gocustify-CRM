"""Read-only rollout check: provider call state is authoritative, not old CRM statuses."""
import asyncio
import sys
from urllib.parse import quote

import httpx


class CallCheckUnavailable(RuntimeError):
    pass


async def check_active_calls(db, config, *, transport=None):
    unfinished = await db.call_logs.count_documents({
        "status": {"$in": ["queued", "initiated", "ringing", "answered", "in_progress"]},
        "ended_at": None,
    })
    runtime = await db.settings.find_one({"type": "telnyx_web_voice_runtime_v1"}) or {}
    connections = sorted({str(value) for value in (
        config.TELNYX_VOICE_APPLICATION_ID, runtime.get("connection_id")) if value})
    if not config.TELNYX_API_KEY or not connections:
        if unfinished:
            raise CallCheckUnavailable(
                f"Telnyx is not configured for a live check and {unfinished} unfinished call record(s) remain. "
                "Configure provider access or review those records before rollout.")
        return {"source": "database", "active_count": 0, "ignored_stored_records": 0}

    async with httpx.AsyncClient(timeout=10.0, transport=transport, follow_redirects=False,
                                  headers={"Authorization": f"Bearer {config.TELNYX_API_KEY}"}) as client:
        async def count(connection):
            try:
                response = await client.get(f"https://api.telnyx.com/v2/connections/{quote(connection, safe='')}/active_calls")
                if response.status_code != 200:
                    raise CallCheckUnavailable(f"Telnyx live-call lookup returned HTTP {response.status_code}; verify provider access and retry.")
                body = response.json()
                data = body.get("data") if isinstance(body, dict) else None
                if not isinstance(data, list):
                    raise CallCheckUnavailable("Telnyx returned an invalid live-call response; retry after provider recovery.")
                # One page suffices: any call blocks rollout; zero means no active calls.
                return len(data)
            except (httpx.HTTPError, ValueError) as exc:
                raise CallCheckUnavailable("Telnyx live-call lookup failed or timed out; retry after provider recovery.") from exc
        counts = await asyncio.gather(*(count(connection) for connection in connections))
    active = sum(counts)
    return {"source": "telnyx", "active_count": active, "checked_connections": len(connections),
            "ignored_stored_records": unfinished if not active else 0}


def report(result):
    if result["active_count"]:
        print(f"Deployment paused: Telnyx reports at least {result['active_count']} live call(s). Retry after they finish.", file=sys.stderr)
        return 3
    print(f"Call check passed ({result['source']}): no live calls; "
          f"{result['ignored_stored_records']} unfinished historical record(s) do not block rollout.")
    return 0


async def main():
    try:
        from app.core.config import settings
        from motor.motor_asyncio import AsyncIOMotorClient
        client = AsyncIOMotorClient(settings.MONGODB_URI,
            serverSelectionTimeoutMS=settings.MONGODB_CONNECT_TIMEOUT_MS,
            connectTimeoutMS=settings.MONGODB_CONNECT_TIMEOUT_MS)
        try:
            return report(await check_active_calls(client[settings.DATABASE_NAME], settings))
        finally:
            client.close()
    except CallCheckUnavailable as exc:
        print(f"Deployment call check unavailable: {exc}", file=sys.stderr)
    except Exception as exc:
        # SDK/database exception strings can contain connection secrets. Print type only.
        print(f"Deployment call check unavailable ({type(exc).__name__}); verify API database/configuration access.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
