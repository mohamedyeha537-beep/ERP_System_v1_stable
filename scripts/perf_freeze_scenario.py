"""Load-test the production freeze scenario (authenticated concurrent GETs).

Usage on TEST only:
  BASE_URL=http://127.0.0.1:8010 PERF_USER=admin PERF_PASS=... \\
    python scripts/perf_freeze_scenario.py --levels 1,5,10,20

Acceptance (report):
  - no 502/504/520
  - lookup-customer p95 ideally < 300ms
  - polling endpoints p95 ideally < 300ms (when shift/session allows)
  - common pages p95 < 1500ms where practical
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx

HOT_PATHS = [
    "/admin/hotel/bookings/new",
    "/admin/hotel/bookings/lookup-customer?q=محمد",
    "/admin/hotel/bookings/lookup-customer?q=091",
    "/pos",
    "/pos/live",
    "/pos/web-chat-rails",
    "/pos/kds-rejected.json",
    "/admin/activity/api/count",
    "/dashboard",
]


def _login(client: httpx.Client, user: str, password: str) -> None:
    r = client.post(
        "/auth/login",
        data={"username": user, "password": password},
        follow_redirects=False,
    )
    if r.status_code not in (302, 303, 200):
        raise SystemExit(f"login failed: {r.status_code}")


def _run_level(
    base: str,
    jar,
    *,
    concurrency: int,
    requests_per_path: int,
) -> tuple[dict[str, list[float]], int, int]:
    paths: list[str] = []
    for _ in range(requests_per_path):
        paths.extend(HOT_PATHS)
    latencies: dict[str, list[float]] = {p.split("?")[0]: [] for p in HOT_PATHS}
    errors = 0
    gateway = 0

    def hit(path: str) -> tuple[str, float, int]:
        key = path.split("?")[0]
        t0 = time.perf_counter()
        with httpx.Client(
            base_url=base, timeout=60.0, cookies=jar, follow_redirects=True
        ) as c:
            r = c.get(path)
            ms = (time.perf_counter() - t0) * 1000.0
            return key, ms, r.status_code

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futs = [pool.submit(hit, p) for p in paths]
        for fut in as_completed(futs):
            key, ms, status = fut.result()
            latencies.setdefault(key, []).append(ms)
            if status in (502, 504, 520) or status >= 500:
                gateway += 1
                errors += 1
            elif status >= 400 and status not in (401, 403):
                # 401 بدون وردية POS متوقع جزئياً — لا يُحسب فشلاً بوابياً
                errors += 1
    return latencies, errors, gateway


def _p95(samples: list[float]) -> float:
    s = sorted(samples)
    if not s:
        return 0.0
    return s[min(len(s) - 1, int(len(s) * 0.95))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("BASE_URL", "http://127.0.0.1:8010"))
    ap.add_argument("--user", default=os.environ.get("PERF_USER", "admin"))
    ap.add_argument("--password", default=os.environ.get("PERF_PASS", ""))
    ap.add_argument("--levels", default="1,5,10,20")
    ap.add_argument("--requests-per-path", type=int, default=4)
    args = ap.parse_args()
    if not args.password:
        print("Set PERF_PASS or --password", file=sys.stderr)
        return 2

    levels = [int(x.strip()) for x in args.levels.split(",") if x.strip()]
    with httpx.Client(base_url=args.base_url, timeout=60.0, follow_redirects=False) as client:
        _login(client, args.user, args.password)
        jar = client.cookies

    worst_rc = 0
    for conc in levels:
        print(f"\n=== concurrency={conc} ===")
        lats, errors, gateway = _run_level(
            args.base_url,
            jar,
            concurrency=conc,
            requests_per_path=args.requests_per_path,
        )
        print(f"errors={errors} gateway_5xx={gateway}")
        if gateway:
            worst_rc = 1
        for path, samples in sorted(lats.items()):
            if not samples:
                continue
            print(
                f"{path:45s} n={len(samples):3d} "
                f"median={statistics.median(samples):7.1f}ms "
                f"p95={_p95(samples):7.1f}ms max={max(samples):7.1f}ms"
            )
            if path.endswith("lookup-customer") and _p95(samples) > 1500:
                worst_rc = max(worst_rc, 1)
    return worst_rc


if __name__ == "__main__":
    raise SystemExit(main())
