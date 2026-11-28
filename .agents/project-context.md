# POS2 / ROOF — Agent project context

> Updated after SEO skills install + read-only architecture pass. Do not invent business facts. Gaps = TODO.

## Architecture

- **Entry:** `run.py` → Uvicorn `app.main:app` (port commonly **8011** via env/CLI; confirm locally).
- **App factory:** `app/main.py` `create_app()` — lifespan loads ORM → `bootstrap_schema` → seeds → sync scheduler.
- **Pattern:** `modules/<domain>/` with `router_web.py` (HTML), `router_api.py` (JSON), `service.py`, `models.py`; routers included from `main.py`.
- **Request flow:** SessionMiddleware → RateLimit → GZip → CSRF → SecurityHeaders → `session["user_id"]` → domain-scope / kiosk guards → `require_login` / `require_permission` / `require_module` → Jinja or JSON.
- **Cross-cutting:** `app/deps.py`, `app/csrf.py`, `app/rate_limit.py`, `app/jinja_env.py`, `app/uploads_router.py`, `infra/*`.

## Key modules

| Module | Role |
|--------|------|
| `authz` | Users, roles/permissions, login, kiosk/PIN guards |
| `platform` | Module enablement (`require_module`) |
| `sales` | POS UI, cart/checkout, invoice edit |
| `catalog` | Products, categories, BOM, import/export |
| `inventory` | Stock, warehouses, transfers, costing |
| `tables` | Dining floor / tables |
| `kds` | Kitchen display |
| `hotel` | Rooms, bookings, shifts, settle, laundry, stay/suites portals |
| `payments` | Methods, purchases, expenses, assets, treasury desk |
| `gl` | General ledger views |
| `receivables` / `payables` | AR/AP |
| `customers` | CRM, loyalty, wallet top-up |
| `pos_shifts` | Cashier shifts |
| `hr` | Employees, attendance, payroll, ZKBio, POS PIN |
| `messaging` / `notifications` / `receipt_whatsapp` | WhatsApp/Hermes, events, receipt WA |
| `printing` | Print jobs + print-agent API |
| `delivery` | Drivers/zones |
| `refunds` | Refunds/voids |
| `reporting` | Reports |
| `shop` | Public ecommerce + `/api/shop` |
| `branding` | Public brand presentation |
| `web_marketing` | Public SEO config, robots/sitemaps, analytics API |
| `seo` | Admin SEO agent ingest (`/admin/seo`, `/api/seo`) |
| `marketing_room` | Marketing agent workspace (approve content) |
| `sync` / `integration` | Online sync + external API keys |
| `backup` / `settings` / `alerts` | Ops |
| `session_activity` / `security` | Audit UI / supervisor OTP |

## Database architecture

- **Preferred:** MySQL/MariaDB (`DATABASE_URL` in `.env` — never commit).
- **ORM:** SQLAlchemy 2.x (`infra/db.py`).
- **Compat:** SQLite (tests/dev); PG helpers exist.
- **Schema:** startup `create_all` + idempotent patches (`schema_bootstrap`, `server_schema_patch` / `sqlite_patch`) + module `schema_ensure`.
- **Alembic:** present (~12 versions) but **live path is often bootstrap/patches** — do not migrate unless asked.
- **Ops SQL:** `deploy/*.sql`.

## Authentication / Authorization

- Starlette sessions (`pos_session` default cookie); `user_id` in session.
- Permissions via `modules/authz` + route deps.
- Module gates via `platform.require_module`.
- Kiosk: cashier → `/pos`; laundry → `/laundry`; hotel shift PIN.
- Domain scope redirects hotel vs restaurant landings.
- Wallet UI ACL: `pos_wallet_access` (cash/bank visibility).

## APIs

- **HTML:** `/admin/*`, `/pos`, `/hotel/*`, `/catalog`, `/auth/*`, …
- **JSON (often CSRF-exempt under `/api/`):** print-agent, sync, integration, shop, chat, hotel guest, suites, web-analytics, seo, marketing-room, messaging.
- Agent APIs typically use tokens/HMAC/API keys + optional IP allowlists.

## Frontend / templates

- Jinja2 (`app/templates/`, nested hotel/stay/treasury/…).
- Bases: `base.html`, `base_pos.html` — Arabic RTL (`lang="ar" dir="rtl"`).
- Static: `app/static/` at `/static`.
- Public SEO partials: `_public_web_head.html`, `_public_web_body.html`.

## Integrations

- WhatsApp / messaging / notifications / receipt WA; Hermes tools.
- Local print agent (`tools/print_agent`, `modules/printing`).
- Door lock agent (`tools/door_lock_agent`).
- Uploads (`/uploads/{path}`) — public media vs login-gated proofs/docs.
- ZKBio HR tools; n8n hooks for SEO/marketing agents.

## Deployment architecture

- `deploy/`: MySQL/PG VPS notes, nginx example, systemd example, security handoff, enablement SQL/txt for Marketing Room / SEO Center.
- Local: `python run.py` → port **8011** (typical).
- **TODO:** confirm production host URL(s) and live systemd unit.

## Testing

- `tests/`: thin suite (~6 modules) — smoke, login/CSRF, sync, seo agent, marketing room, breakfast settle.
- SQLite fixtures; money/authz/IDOR largely under-tested.

## Security-sensitive components

- CSRF (`app/csrf.py`) — `/api/`, `/static/`, `/uploads/`, login often exempt.
- Rate limit (`app/rate_limit.py`) — in-memory buckets.
- Sessions / `SECRET_KEY` (`infra/config.py`).
- Uploads path checks; sensitive prefixes intended to require login (object-level ACL gaps noted in audits).
- Wallets / treasury / refunds / invoice edit.
- Integration/sync keys + allowlists/HMAC flags.
- Guest documents / payment proofs.
- Supervisor OTP (`modules/security`).

## SEO / public-facing components

**Present**
- `/robots.txt`, `/sitemap.xml`, `/sitemap-products.xml`, `/sitemap-rooms.xml`, `/sitemap-images.xml` (`web_marketing`).
- Meta/OG/Twitter/canonical/robots + JSON-LD hooks via `_public_web_head.html` / `build_json_ld`.
- Entity SEO columns on products/rooms (admin SEO Center) — **public templates often do not consume them yet**.
- Public: `/shop`, `/offers`, `/about`, `/stay/*`, `/suites/*`, `/chat`, tokenized housekeeping links.

**Gaps (audit)**
- Product detail is largely JS/`?product=` — weak crawlable HTML.
- Absolute canonical/OG/schema/sitemap locs need `public_base_url`.
- Thin/hidden offers/about can still appear in sitemap.
- Private `/stay/my/{token}` may inherit `index,follow`.
- No `llms.txt`; FAQ schema rarely wired; weak NAP/local schema.
- Root `/` is ERP, not a marketing landing.

## Marketing-related components

- `web_marketing`, `seo`, `marketing_room`, `branding`, `shop`, hotel stay/suites.
- Docs: `docs/roof-pos-marketing-features-ar.md`, ecommerce/SaaS/hotel roadmaps.
- Deploy enablement notes for Marketing Room / SEO Center.
- **TODO:** legal entity, sold URLs, pricing, ICP, competitors, SLAs.

## Agent Skills (installed for this phase)

- **Agentic SEO (Bhanunamikaze):** `.cursor/skills/seo/` + `.cursor/rules/seo.mdc` (+ mirrored `.agents/skills/seo`).
- **Web quality (addyosmani):** `accessibility`, `best-practices`, `core-web-vitals`, `performance`, `web-quality-audit`, `seo-web-quality` (addy SEO preserved separately from Agentic `seo`).
- Prior packs: addyosmani/agent-skills + erron-ai marketing skills under `.agents/skills/`.

## Adopted workflows

**Feature:** `idea-refine` → `spec-driven-development` → `planning-and-task-breakdown` → `incremental-implementation` → `test-driven-development` → `code-review-and-quality` → `security-and-hardening` → optional `performance-optimization` → `shipping-and-launch`

**Bug:** `debugging-and-error-recovery` → minimal fix → tests → review → security if auth/API/DB/uploads/payments

**SEO:** activate Agentic `seo` / `seo-audit` / `core-web-vitals` / `performance` — report first, no live publish without approval

**Marketing:** read `.agents/product-marketing-context.md` first; no campaigns without approval
