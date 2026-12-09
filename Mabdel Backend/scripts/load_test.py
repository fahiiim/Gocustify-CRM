"""Read-only authenticated HTTP workload runner. Never submits calls or payments."""
import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import time
import httpx


async def measure(base_url, paths, total, concurrency, tokens=(), transport=None):
    latencies, codes = [], Counter()
    queue = asyncio.Queue()
    for index in range(total):
        queue.put_nowait(index)
    async with httpx.AsyncClient(timeout=30, transport=transport, limits=httpx.Limits(max_connections=concurrency),
                                 follow_redirects=False, trust_env=False) as client:
        async def worker():
            while not queue.empty():
                try:
                    index = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                headers = {"Authorization": "Bearer " + tokens[index % len(tokens)]} if tokens else {}
                start = time.perf_counter()
                try:
                    response = await client.get(base_url.rstrip('/') + paths[index % len(paths)], headers=headers)
                    codes[str(response.status_code)] += 1
                except httpx.HTTPError:
                    codes["transport_error"] += 1
                latencies.append((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(concurrency)))
        elapsed = time.perf_counter() - start
    ordered = sorted(latencies)
    def percentile(p):
        return round(ordered[min(len(ordered) - 1, int((len(ordered) - 1) * p))], 2)
    return {"requests": len(latencies), "concurrency": concurrency, "seconds": round(elapsed, 3),
            "requests_per_second": round(len(latencies) / max(elapsed, .001), 2), "status_counts": dict(codes),
            "p50_ms": percentile(.5), "p95_ms": percentile(.95), "p99_ms": percentile(.99)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--path', action='append', default=[])
    parser.add_argument('--requests', type=int, default=100)
    parser.add_argument('--concurrency', type=int, default=10)
    parser.add_argument('--token-file', help='One test-account token per line; tokens are never printed')
    parser.add_argument('--output', default='load-results.json')
    args = parser.parse_args()
    if not 1 <= args.concurrency <= 2000 or args.requests < 1:
        parser.error('Use positive request counts and concurrency between 1 and 2000.')
    paths = args.path or ['/health']
    if any(not p.startswith('/') or p.startswith('//') for p in paths):
        parser.error('Paths must start with a single slash.')
    tokens = [line.strip() for line in Path(args.token_file).read_text().splitlines() if line.strip()] if args.token_file else []
    result = asyncio.run(measure(args.base_url, paths, args.requests, args.concurrency, tokens))
    Path(args.output).write_text(json.dumps(result, indent=2))
    print(json.dumps(result))
