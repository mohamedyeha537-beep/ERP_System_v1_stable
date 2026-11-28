"""اختبار تحميل قراءة فقط — مسارات مصادقة شائعة.

الاستخدام على TEST:
  BASE_URL=http://127.0.0.1:8010 \\
  PERF_USER=admin PERF_PASS=... \\
  python scripts/perf_load_smoke.py --concurrency 5 --requests 20

لا ينفّذ POST مدمّراً. يقيس median/p95 لصفحات GET.
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx

DEFAULT_PATHS = [
    "/dashboard",
    "/admin/hotel/dashboard",
    "/admin/hotel/bookings",
    "/admin/hotel/bookings/new",
    "/admin/hotel/bookings/lookup-customer?q=احمد",
    "/admin/hotel/debts",
    "/pos/treasury/desk",
    "/pos/treasury",
    "/pos/live",
    "/pos/web-chat-rails",
    "/pos/kds-rejected.json",
    "/reports/receivables?balance_only=1",
    "/reports/payables",
    "/admin/gl/journal",
    "/admin/customers",
    "/admin/activity/api/count",
]


def _login(client: httpx.Client, user: str, password: str) -> None:
    r = client.post(
        "/auth/login",
        data={"username": user, "password": password},
        follow_redirects=False,
    )
    if r.status_code not in (302, 303, 200):
        raise SystemExit(f"login failed: {r.status_code}")


def _one(base: str, cookie: str, path: str) -> tuple[str, float, int]:
    t0 = time.perf_counter()
    with httpx.Client(base_url=base, timeout=60.0, cookies={"pos_session": cookie} if cookie else None) as c:
        # reuse jar from caller instead
        pass
    return path, 0.0, 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("BASE_URL", "http://127.0.0.1:8010"))
    ap.add_argument("--user", default=os.environ.get("PERF_USER", "admin"))
    ap.add_argument("--password", default=os.environ.get("PERF_PASS", ""))
    ap.add_argument("--concurrency", type=int, default=5)
    ap.add_argument("--requests", type=int, default=20)
    ap.add_argument("--paths", nargs="*", default=DEFAULT_PATHS)
    args = ap.parse_args()
    if not args.password:
        print("Set PERF_PASS or --password", file=sys.stderr)
        return 2

    with httpx.Client(base_url=args.base_url, timeout=60.0, follow_redirects=False) as client:
        _login(client, args.user, args.password)
        jar = client.cookies

    paths = list(args.paths) * max(1, args.requests // max(1, len(args.paths)))
    paths = paths[: args.requests]

    latencies: dict[str, list[float]] = {p: [] for p in args.paths}
    errors = 0

    def hit(path: str) -> tuple[str, float, int]:
        t0 = time.perf_counter()
        with httpx.Client(
            base_url=args.base_url, timeout=60.0, cookies=jar, follow_redirects=True
        ) as c:
            r = c.get(path)
            ms = (time.perf_counter() - t0) * 1000.0
            return path.split("?")[0], ms, r.status_code

    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futs = [pool.submit(hit, p) for p in paths]
        for fut in as_completed(futs):
            path, ms, status = fut.result()
            if status >= 400:
                errors += 1
            key = path if path in latencies else next(iter(latencies))
            latencies.setdefault(key, []).append(ms)

    print(f"base={args.base_url} concurrency={args.concurrency} requests={len(paths)} errors={errors}")
    for path, samples in latencies.items():
        if not samples:
            continue
        samples_sorted = sorted(samples)
        p95 = samples_sorted[min(len(samples_sorted) - 1, int(len(samples_sorted) * 0.95))]
        print(
            f"{path:40s} n={len(samples):3d} "
            f"median={statistics.median(samples):7.1f}ms "
            f"p95={p95:7.1f}ms max={max(samples):7.1f}ms"
        )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
