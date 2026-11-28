# -*- coding: utf-8 -*-
"""Create performance-only commit on branch perf/systemwide-2026-09 (worktree)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WT = ROOT.parent / "pos2-perf-commit"
BRANCH = "perf/systemwide-2026-09"


def run(cmd, *, cwd=ROOT, check=True):
    print("+", " ".join(cmd), flush=True)
    p = subprocess.run(cmd, cwd=str(cwd), text=True, capture_output=True)
    if check and p.returncode != 0:
        print(p.stdout)
        print(p.stderr)
        raise SystemExit(p.returncode)
    return p


def copy(rel: str) -> None:
    src, dst = ROOT / rel, WT / rel
    if not src.exists():
        raise SystemExit(f"missing {rel}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    print("copy", rel, flush=True)


def head(rel: str) -> str:
    return run(["git", "show", f"HEAD:{rel}"]).stdout


def extract_func(src: str, name: str) -> str:
    start = src.find(f"def {name}(")
    if start < 0:
        raise SystemExit(f"no {name}")
    i = start + 1
    while True:
        a, b = src.find("\ndef ", i), src.find("\nclass ", i)
        cands = [x for x in (a, b) if x >= 0]
        if not cands:
            return src[start:].rstrip() + "\n"
        end = min(cands) + 1
        return src[start:end].rstrip() + "\n"


def replace_func(src: str, name: str, new: str) -> str:
    start = src.find(f"def {name}(")
    if start < 0:
        raise SystemExit(f"replace: no {name}")
    i = start + 1
    while True:
        a, b = src.find("\ndef ", i), src.find("\nclass ", i)
        cands = [x for x in (a, b) if x >= 0]
        if not cands:
            return src[:start] + new.rstrip() + "\n"
        end = min(cands) + 1
        return src[:start] + new.rstrip() + "\n\n\n" + src[end:].lstrip("\n")


def main() -> None:
    os.chdir(ROOT)
    run(["git", "worktree", "remove", "--force", str(WT)], check=False)
    if WT.exists():
        shutil.rmtree(WT, ignore_errors=True)
    run(["git", "branch", "-D", BRANCH], check=False)
    run(["git", "worktree", "add", "-b", BRANCH, str(WT), "HEAD"])

    # Files copied as-is (performance remediation content)
    for rel in [
        "app/perf_middleware.py",
        "infra/startup_lock.py",
        "infra/config.py",
        "alembic/versions/20260919_0012_customers_perf_indexes.py",
        "alembic/versions/20260919_0013_list_perf_indexes.py",
        "modules/payments/treasury_debts_alert.py",
        "modules/customers/wallet_credits.py",
        "modules/customers/hotel_customers_router.py",
        "modules/customers/stats.py",
        "modules/customers/account_balance.py",
        "modules/customers/router_web.py",
        "modules/customers/service.py",
        "modules/hotel/nav_badges.py",
        "modules/hotel/booking_debts.py",
        "modules/hotel/bookings_report.py",
        "modules/hotel/dashboard.py",
        "modules/kds/router_web.py",
        "modules/dashboard_notify/router_web.py",
        "modules/payables/router_web.py",
        "modules/payables/service.py",
        "modules/receivables/router_web.py",
        "modules/receivables/service.py",
        "scripts/cleanup_stale_hotel_debts.py",
        "scripts/perf_load_smoke.py",
        "scripts/backfill_hotel_customers.py",
        "scripts/backfill_pos_shortages.py",
        "tests/test_perf_wave2_lists.py",
        "tests/test_nav_badge_perf.py",
        "tests/test_customers_perf.py",
        "tests/test_hotel_customers_desk.py",
        "docs/PERFORMANCE_SYSTEMWIDE_2026-09.md",
        "docs/PERFORMANCE_REMEDIATION_2026-09.md",
        "app/templates/hotel/customers_desk.html",
        "app/templates/hotel/bookings_list.html",
        "app/templates/admin_customers.html",
        "app/templates/reports_receivables.html",
        "app/templates/reports_payables.html",
    ]:
        copy(rel)

    # --- main.py from HEAD + perf instrumentation / multi-worker hooks ---
    t = head("app/main.py")
    if "PerformanceMiddleware" not in t:
        needle = "    app.add_middleware(RateLimitMiddleware)\n"
        if needle not in t:
            raise SystemExit("RateLimitMiddleware not in HEAD main")
        t = t.replace(
            needle,
            needle
            + "\n    from app.perf_middleware import PerformanceMiddleware, install_sqlalchemy_query_counter\n\n"
            + "    app.add_middleware(PerformanceMiddleware)\n"
            + "    try:\n"
            + "        from infra.db import get_engine as _ge\n\n"
            + "        install_sqlalchemy_query_counter(_ge())\n"
            + "    except Exception:\n"
            + "        pass\n",
            1,
        )
    if "try_advisory_lock" not in t:
        t = t.replace(
            "    engine = get_engine()\n    bootstrap_schema(engine)\n",
            "    engine = get_engine()\n"
            "    _settings = get_settings()\n"
            "    from infra.startup_lock import try_advisory_lock\n\n"
            "    with try_advisory_lock(engine, \"baytak_startup_seed\", timeout_sec=120):\n"
            "        if getattr(_settings, \"bootstrap_create_all\", True):\n"
            "            bootstrap_schema(engine)\n",
            1,
        )
    if "hotel_customers_router" not in t:
        if "from modules.customers.router_web import router as customers_router\n" in t:
            t = t.replace(
                "from modules.customers.router_web import router as customers_router\n",
                "from modules.customers.router_web import router as customers_router\n"
                "from modules.customers.hotel_customers_router import router as hotel_customers_router\n",
                1,
            )
        if "app.include_router(customers_router)\n" in t and "hotel_customers_router" in t:
            t = t.replace(
                "app.include_router(customers_router)\n",
                "app.include_router(customers_router)\n    app.include_router(hotel_customers_router)\n",
                1,
            )
    # Gate start_scheduler if present
    if "start_scheduler()" in t and "run_background_jobs" not in t:
        t = t.replace(
            "        start_scheduler()\n",
            "        if getattr(get_settings(), \"run_background_jobs\", True):\n"
            "            from infra.startup_lock import run_once_per_cluster\n\n"
            "            run_once_per_cluster(\n"
            "                get_engine(),\n"
            "                \"baytak_background_jobs\",\n"
            "                start_scheduler,\n"
            "                label=\"background-jobs\",\n"
            "            )\n"
            "        else:\n"
            "            print(\"Background jobs disabled (RUN_BACKGROUND_JOBS=false)\", flush=True)\n",
            1,
        )
    (WT / "app/main.py").write_text(t, encoding="utf-8", newline="\n")
    print("wrote patched app/main.py", flush=True)

    # --- GL limit only ---
    g = head("modules/gl/router_web.py")
    g2 = g.replace(
        '    page = max(0, int(request.query_params.get("page", "0") or "0"))\n    limit = 50\n',
        '    page = max(0, int(request.query_params.get("page", "0") or "0"))\n'
        '    try:\n'
        '        limit = max(1, min(int(request.query_params.get("limit", "50") or "50"), 100))\n'
        '    except ValueError:\n'
        '        limit = 50\n',
        1,
    )
    (WT / "modules/gl/router_web.py").write_text(g2, encoding="utf-8", newline="\n")

    # --- base.html activity poll from current ---
    head_b = head("app/templates/base.html")
    cur_b = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    pat = re.compile(
        r"\(function \(\) \{\s*var bell = document\.getElementById\(\"header-activity-bell\"\).*?\n    \}\)\(\);",
        re.S,
    )
    hm, cm = pat.search(head_b), pat.search(cur_b)
    if hm and cm:
        head_b = head_b[: hm.start()] + cm.group(0) + head_b[hm.end() :]
        (WT / "app/templates/base.html").write_text(head_b, encoding="utf-8", newline="\n")
        print("patched base.html activity", flush=True)
    else:
        print("WARN skip base.html", flush=True)

    # --- pos_shifts: strip GET backfill ---
    ps = head("modules/pos_shifts/router_web.py")
    ps2 = ps.replace("        backfill_shortages_from_closed_shifts(db)\n", "")
    ps2 = re.sub(
        r"[ \t]*from modules\.pos_shifts\.loyalty_settlement import reconcile_loyalty_false_shortages\n"
        r"[ \t]*reconcile_loyalty_false_shortages\(db\)\n",
        "        # قراءة فقط — لا backfill على GET\n",
        ps2,
        count=1,
    )
    (WT / "modules/pos_shifts/router_web.py").write_text(ps2, encoding="utf-8", newline="\n")
    print("patched pos_shifts", flush=True)

    # --- booking_service: pagination helpers from current ---
    cur_bs = (ROOT / "modules/hotel/booking_service.py").read_text(encoding="utf-8")
    head_bs = head("modules/hotel/booking_service.py")
    fb = extract_func(cur_bs, "_bookings_filter_stmt")
    cb = extract_func(cur_bs, "count_bookings")
    lb = extract_func(cur_bs, "list_bookings")
    head_bs = replace_func(head_bs, "list_bookings", lb)
    idx = head_bs.find("def list_bookings(")
    head_bs = head_bs[:idx] + fb + "\n\n" + cb + "\n\n" + head_bs[idx:]
    if "from sqlalchemy import exists" not in head_bs and "exists," not in head_bs:
        head_bs = head_bs.replace(
            "from sqlalchemy import ",
            "from sqlalchemy import exists, func, or_, ",
            1,
        )
    (WT / "modules/hotel/booking_service.py").write_text(head_bs, encoding="utf-8", newline="\n")
    print("patched booking_service", flush=True)

    # --- router_bookings: bookings_list from current + debts GET cleanup removal ---
    cur_rb = (ROOT / "modules/hotel/router_bookings.py").read_text(encoding="utf-8")
    head_rb = head("modules/hotel/router_bookings.py")
    if "count_bookings," not in head_rb:
        head_rb = head_rb.replace("    list_bookings,\n", "    list_bookings,\n    count_bookings,\n", 1)
    bl = extract_func(cur_rb, "bookings_list")
    head_rb = replace_func(head_rb, "bookings_list", bl)
    head_rb = head_rb.replace("        cleanup_stale_debt_alerts,\n", "")
    head_rb = head_rb.replace(
        "        if cleanup_stale_debt_alerts(db):\n            db.commit()\n        open_rows, total = open_debts_summary(db)\n",
        "        # GET read-only: no cleanup_stale_debt_alerts\n        open_rows, total = open_debts_summary(db)\n",
    )
    (WT / "modules/hotel/router_bookings.py").write_text(head_rb, encoding="utf-8", newline="\n")
    print("patched router_bookings", flush=True)

    # Stage
    run(["git", "add", "-A"], cwd=WT)
    staged = run(["git", "diff", "--cached", "--name-only"], cwd=WT).stdout.splitlines()
    bad = [p for p in staged if re.search(r"(\.env|credentials|uploads/|\.db$|secret)", p, re.I)]
    if bad:
        raise SystemExit(f"refusing secrets/runtime: {bad}")
    print("STAGED FILES:")
    for p in staged:
        print(" ", p)

    msg = (
        "perf: system-wide list/nav remediation and request observability\n\n"
        "Bound customers/bookings/receivables/payables lists, SQL-first hotel "
        "debts/dashboard summaries, shared badge caches, GET read-only paths, "
        "permanent request timing headers, and index-only Alembic revisions "
        "20260919_0012 and 20260919_0013.\n"
    )
    run(["git", "commit", "-m", msg], cwd=WT)
    sha = run(["git", "rev-parse", "HEAD"], cwd=WT).stdout.strip()
    (ROOT / ".perf_sha").write_text(sha + "\n", encoding="utf-8")
    print("PERF_SHA=" + sha)
    run(["git", "show", "--stat", "--oneline", "HEAD"], cwd=WT)
    run(["git", "status", "-sb"], cwd=WT)


if __name__ == "__main__":
    main()
