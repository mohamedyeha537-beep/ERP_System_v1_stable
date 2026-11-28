# System-wide performance remediation — Baytak ERP/POS (2026-09)

## Executive verdict

System-wide slowness was driven by **shared navigation badges rebuilding folios**, plus **unbounded list pages** (bookings, debts, receivables, payables) that called `build_folio` / scanned all sales per request. Wave-1 fixed shared badges + customers. **Wave-2** paginates/bounds the remaining high-traffic lists, makes debts/dashboard SQL-first, and completes permanent request observability.

One slow request must not freeze the ERP → multi-worker + no GET writes + bounded lists.

---

## Wave-2 changes (this completion)

### Shared / global
- `app/perf_middleware.py` — `total_ms`, `db_query_count`, `db_total_ms`, slow ≥1s, `X-Response-Time-Ms`
- Activity poll: 45s + visibility pause; `/admin/activity/api/count` adds `Cache-Control: private, max-age=15`
- Nav badges (prior): SQL COUNT + cache

### Bookings
- `list_bookings` + `count_bookings` + router pagination (50/max 100)
- GET `/bookings` no longer runs `_boot`/`commit`
- `bookings_list_pay_summaries` — bulk SQL (debts + open charges + wallets), **no `build_folio`**

### Debts / treasury lists
- `open_debts_summary` — recorded OPEN remaining only (no folio filter on GET)
- `hotel_open_balances` — snapshot via pay summaries, limit 500 candidates
- Debts GET: **no** `cleanup_stale_debt_alerts` (use `scripts/cleanup_stale_hotel_debts.py`)

### Hotel dashboard
- `build_room_dashboard` preloads pay summaries for active bookings — **no per-room `build_folio`**

### Receivables / payables / GL
- Receivables: bulk loyalty + laundry exclusion + room charges; page pagination; single scan for summary+list
- Payables: pagination + SQL-lean summary loop
- GL journal: already paginated; `limit` capped at 100

### Indexes (Alembic)
- `20260919_0012_customers_perf_indexes.py`
- `20260919_0013_list_perf_indexes.py` — room_charges(booking,settled), debts.status, loyalty(sale,kind), purchase_payments

---

## Routes optimized / paginated

| Route | Pagination | N+1 / folio removed |
|-------|------------|---------------------|
| `/admin/customers` | yes | bulk stats (wave-1) |
| `/admin/hotel/bookings` | yes | pay summaries SQL |
| `/admin/hotel/debts` | bounded open balances | no folio/cleanup on GET |
| `/admin/hotel/dashboard` | n/a (rooms) | bulk pay summaries |
| `/reports/receivables` | yes | bulk loyalty/laundry |
| `/reports/payables` | yes | bounded list |
| `/admin/gl/journal` | yes (cap 100) | already |
| `/admin/activity/api/count` | n/a | cache header |

---

## Remaining known slower paths (monitor, not blockers for common ERP)

1. Period hotel financial reports that still call `_booking_to_row` → `build_folio` (export/report, not daily nav)
2. Booking **detail** folio (intentional accuracy)
3. Some inventory admin rebuilds (`rebuild_stock_balances`) — maintenance, not every GET
4. Hotel settle tab with large unlinked room sets — monitor with headers

---

## Multi-worker

- Safe: **YES** (advisory lock `baytak_startup_seed` + `baytak_background_jobs` via `run_once_per_cluster`; Alembic remains deploy step; `BOOTSTRAP_CREATE_ALL` under lock; set `RUN_BACKGROUND_JOBS=false` on all but one worker *or* rely on cluster lock)
- **Recommended workers: 3** initially (2–4 OK on 15 GiB host)
- Per-worker pool default `DB_POOL_SIZE=5` + `DB_MAX_OVERFLOW=10` → with 3 workers budget ~45 MySQL connections; raise MySQL `max_connections` if needed
- Enable only after TEST freeze-scenario smoke passes (`scripts/perf_freeze_scenario.py`)
- Do **not** enable until this audit: SAFE

### Freeze-incident wave (2026-09 concurrency)

- `lookup_booking_customers` — no per-row `customer_money_balance` / stats; hard limit 20
- `/pos/web-chat-rails` — pending chat only (no full sidebar rebuild)
- `/pos/live` — GET read-only (no migrate/commit)
- Frontend: single timer, `document.hidden` pause, AbortController, debounce 400ms, backoff
- Alembic `20260919_0014_lookup_poll_indexes`
- Tests: `tests/test_concurrency_freeze_remediation.py`

---

## Deploy (TEST first — do not prod until checklist green)

See final report section in chat / keep using existing TEST service `:8010` then prod `:8020`.
