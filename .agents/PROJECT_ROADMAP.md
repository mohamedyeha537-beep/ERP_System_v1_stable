# POS2 / ROOF — خطة المشروع وحالة التنفيذ

> **المصدر الدائم** لمسار مهارات الـagents (أمن، SEO تقني، تسويق) وحالة كل مرحلة.  
> **آخر تحديث:** 2026-09-02 (commits Gate 0 + Phase B؛ Phase C architecture review)  
> **يُقرأ مع:** [project-context.md](./project-context.md) و [product-marketing-context.md](./product-marketing-context.md)

---

## كيف يستخدم الـAgent هذا الملف

1. **قبل أي مهمة** في هذا المشروع: اقرأ `project-context.md` ثم `PROJECT_ROADMAP.md`.
2. **بعد إنجاز مرحلة** (أو جزء معتمد منها): حدّث عمود **الحالة** و**آخر تحديث** في هذا الملف.
3. **لا تغيّر ترتيب المراحل** ولا تُدخل مرحلة جديدة بين مرحلتين دون موافقة صريحة من المستخدم.
4. **لا تخلط** commits الأمن / SEO / التسويق / المنتج — راجع [قواعد Git](#قواعد-git-والـcommits).
5. **تعديلات المنتج** (فندق، POS، محفظة…) مسار منفصل؛ عند العودة لمسار المهارات استخدم العبارة المتفق عليها أدناه.

---

## العودة لمسار المهارات

**العبارة المتفق عليها:**

> **«ارجع لخطة المهارات»**

**المعنى:** استكمال مسار الأمن / SEO / التسويق من حيث توقفنا، **بدون** خلطه بتعديلات المنتج الجارية إلا إذا طلب المستخدم صراحةً.

---

## ملخص الحالة (نظرة سريعة)

| # | المرحلة | الحالة | ملاحظة |
|---|---------|--------|--------|
| 0 | تثبيت المهارات والسياق | ✅ مكتمل | 44 مهارة |
| 0.5 | تحليل Read-Only | ✅ مكتمل | تقرير كود/أمن/SEO — بلا إصلاحات تلقائية |
| A | Security Hardening | ✅ مكتمل (محلي) | IDOR، SSRF، CSRF، wallet fail-closed |
| A.5 | Security Closure | ✅ مكتمل (محلي) | manifest + marketing_room HTTP + door-lock |
| **G0** | **Gate 0 — Security Checkpoint** | ✅ **committed** | `ada5788` — 20 ملف أمن |
| G0-HTTPS | `SESSION_HTTPS_ONLY` على TEST | ⏸️ معلّق | سكربت جاهز؛ تفعيل يدوي على السيرفر |
| B | Technical SEO | ✅ **committed** | `2237724` — 9 ملفات؛ 77 اختبار |
| C | SEO Center (ERP) | ⏸️ **Sprint 1 منفَّذ محلياً** | Registry+Scanner+Dashboard — **بلا commit بعد** |
| D | Production hardening (اختياري) | 🔜 لم يبدأ | HMAC sync، CWV ميداني، AEO/GEO تنفيذ |
| — | إكمال سياق التسويق (TODO) | 🔜 لم يبدأ | حقول فارغة في `product-marketing-context.md` |
| — | نسخ مهارات عالمية (`~/.cursor/skills/`) | ⏸️ اختياري | لم يُطلب |

**Legend:** ✅ مكتمل · ⏸️ معلّق/بانتظار موافقة · 🔜 قادم · 🚫 متوقف عمداً

---

## القواعد المتفق عليها

### Git والـcommits

- **لا** `git add .` ولا `git add -A` على شجرة مختلطة.
- **لا** Undo All ولا commit شامل يmezج أمن + منتج + SEO.
- **استخدم** `git add -p` للملفات المختلطة (مثل `modules/hotel/router_bookings.py`).
- **ترتيب commits المقترح:**
  1. Gate 0 — أمن فقط (حسب `deploy/PHASE_A_SECURITY_MANIFEST.md`)
  2. Phase B — SEO تقني فقط
  3. Phase C — تسويق/محتوى (بعد موافقة)
  4. Product — commits منفصلة حسب الميزة
- **لا commit** إلا بطلب صريح من المستخدم.
- **لا** commit لـ `.env` أو أسرار.

### بيئة ونشر

| متغير | TEST `pos.baytak.ly` | PRODUCTION `baytak.baytak.ly` | Local / pytest |
|--------|----------------------|-------------------------------|----------------|
| `SESSION_HTTPS_ONLY` | `true` (مقترح — **لم يُفعَّل على السيرفر بعد**) | `true` (مقترح — **لا تغيير بدون موافقة**) | `false` (TestClient HTTP) |
| `ONLINE_SYNC_REQUIRE_HMAC` | `false` | `false` | — |

- **لا تعدّل `.env` تلقائياً** — قدم القيمة والسبب فقط حتى الموافقة.
- **لا تنشر Production** ولا تبدأ حملات/مقالات/live SEO دون موافقة.
- **لا تغيّر DB schema** ولا migrations في Phase B/C إلا بطلب صريح.

### سير العمل حسب نوع الم task

| النوع | المسار |
|-------|--------|
| ميزة | `idea-refine` → `spec-driven-development` → `planning-and-task-breakdown` → `incremental-implementation` → `test-driven-development` → `code-review-and-quality` → `security-and-hardening` |
| Bug | `debugging-and-error-recovery` → إصلاح minimal → tests → review |
| SEO | Agentic `seo` / `seo-audit` / `core-web-vitals` / `performance` — **تقرير أولاً** |
| Marketing | اقرأ `product-marketing-context.md` — **لا حملات بدون موافقة** |

---

## المراحل — تفصيل

### المرحلة 0 — تثبيت المهارات والسياق ✅

**الحالة:** مكتمل (2026-08-30 تقريباً)

**ما أُنجز:**
- 44 مهارة في `.agents/skills/` + مرآة `.cursor/skills/`
- مصادر: addyosmani/agent-skills، erron-ai/marketing-skills، addyosmani/web-quality-skills، Bhanunamikaze/Agentic-SEO-Skill
- `skills-lock.json`
- `.agents/project-context.md`
- `.agents/product-marketing-context.md` (حقول TODO متبقية)

**لم يُنفَّذ (عمداً):**
- مهارات Matt Pocock — نوقشت ولم تُثبَّت
- نسخ عالمي إلى `~/.cursor/skills/`

---

### المرحلة 0.5 — تحليل Read-Only ✅

**الحالة:** مكتمل

**ما أُنجز:**
- تقرير كود / أمن / SEO / أفكار تحسين
- **بدون** تنفيذ إصلاحات تلقائية — انتظر موافقة المستخدم

---

### المرحلة A — Security Hardening ✅

**الحالة:** مكتمل محلياً (2026-09-01)

| محور | التغيير |
|------|---------|
| A1 IDOR | `app/upload_authorization.py` + ACL في `app/uploads_router.py` |
| A2 SSRF | `modules/common/safe_http_url.py` + `modules/common/safe_http.py` |
| A3 CSRF | `app/csrf.py` — Pure ASGI؛ login معفى |
| A4 Wallet | `modules/authz/pos_wallet_access.py` — fail-closed |
| Callers | messaging، kds، marketing_room → `open_safe_http` |
| Tests | `tests/test_security_phase_a.py`، `tests/test_login_csrf_body.py` |

---

### المرحلة A.5 — Security Closure & Production Readiness ✅

**الحالة:** مكتمل محلياً (2026-09-01)

**ما أُنجز:**
- `deploy/PHASE_A_SECURITY_MANIFEST.md` — عزل ملفات الأمن
- marketing_room: Meta graph + n8n عبر safe HTTP
- door-lock: `modules/hotel/lock_cards.py` — loopback + منفذ ضيق
- `router_bookings.py`: hunk التحقق من `hotel_lock_encoder_url` فقط (للـcommit الأمني)
- إصلاح flaky: `tests/test_sync.py`
- تقارير جاهزية: `SESSION_HTTPS_ONLY`، `ONLINE_SYNC_REQUIRE_HMAC` (لا تفعيل HMAC بعد)

**مراجع:** `deploy/PHASE_A_SECURITY_MANIFEST.md`

---

### Gate 0 — Security Checkpoint ✅

**الحالة:** committed — `ada5788` (2026-09-02)

**Staged files (20):**

```
app/csrf.py
app/upload_authorization.py
app/uploads_router.py
deploy/PHASE_A_SECURITY_MANIFEST.md
modules/authz/pos_wallet_access.py
modules/common/safe_http.py
modules/common/safe_http_url.py
modules/hotel/lock_cards.py
modules/hotel/router_bookings.py          ← hunk أمان فقط (+6 أسطر)
modules/kds/service.py
modules/marketing_room/ai_client.py
modules/marketing_room/campaign_manager.py
modules/marketing_room/pipeline.py
modules/messaging/hermes_ai.py
modules/messaging/providers/telegram.py
modules/messaging/providers/textmebot.py
modules/messaging/web_chat_service.py
tests/test_security_phase_a.py
tests/test_seo_agent.py                   ← تكييف CSRF فقط (staged)
tests/test_sync.py
```

**ملفات مختلطة (انتبه):**

| ملف | staged | unstaged |
|-----|--------|----------|
| `modules/hotel/router_bookings.py` | hunk encoder URL | ~867 سطر منتج |
| `tests/test_seo_agent.py` | CSRF headers | عزل env (Phase B) |

**Commit:** `security: harden uploads csrf ssrf and access controls`

---

### Gate 0-HTTPS — SESSION_HTTPS_ONLY على TEST ⏸️

**الحالة:** معلّق — السكربت جاهز؛ التفعيل على السيرفر يدوي

**ما هو جاهز:**
- `deploy/enable_session_https_only_test.sh`
- `tests/conftest.py` يفرض `SESSION_HTTPS_ONLY=false` للاختبارات

**ما ينتظر:**
- تشغيل السكربت على TEST + `systemctl restart`
- تحقق يدوي: login، logout، session، admin forms، AJAX/fetch، CSRF عبر HTTPS
- التأكد أن `Set-Cookie` يحتوي `Secure`

**PRODUCTION:** لم يُغيَّر — لا تغيير بدون موافقة.

---

### المرحلة B — Technical SEO ✅

**الحالة:** committed — `2237724` (2026-09-02)

**النطاق (B1–B10):**

| ID | الموضوع | الحالة |
|----|---------|--------|
| B1 | Crawlability & indexability | ✅ |
| B2 | robots.txt ديناميكي | ✅ |
| B3 | Sitemap (عام فقط) | ✅ |
| B4 | Canonical مركزي (`PUBLIC_BASE_URL`) | ✅ |
| B5 | Metadata (title, OG, Twitter) | ✅ |
| B6 | Schema / JSON-LD (بدون Review/Rating مختلق) | ✅ |
| B7 | Images (alt, dimensions, LCP hints) | ✅ quick wins |
| B8 | Core Web Vitals | ✅ quick wins فقط — لا refactors كبيرة |
| B9 | Arabic / Local SEO readiness | ✅ جزئي — TODO للعنوان/الهاتف إن غابت الإعدادات |
| B10 | AEO/GEO | ✅ **تحليل فقط** — لا محتوى |

**ملفات Phase B (غير staged مع Gate 0):**

```
modules/web_marketing/seo_public.py
modules/web_marketing/service.py          ← إن وُجدت تعديلات SEO
app/templates/_public_web_head.html
app/templates/base.html
app/templates/base_pos.html
app/templates/shop.html
tests/test_technical_seo_phase_b.py
tests/conftest.py
deploy/enable_session_https_only_test.sh
```

**اختبارات:** `tests/test_technical_seo_phase_b.py` — **77 passed** (full suite بعد commit)

**متبقٍ (لا يمنع Phase C):**
- canonical أدق لمسارات `?product=` / `?category=`
- NAP/Local SEO عند توفر بيانات الشركة
- قياس CrUX ميداني (LCP/CLS/INP)
- ضغط صور / AVIF — اقتراح لاحق

**Commit:** `seo: establish technical seo foundation`

**ملاحظة:** `deploy/enable_session_https_only_test.sh` **خارج** commit SEO — deployment utility منفصل.

---

### المرحلة C — SEO Center (ERP) ⏸️

**الحالة:** Architecture Review مُسلّم (2026-09-02) — **بانتظار موافقة قبل أي كود**

**المتطلبات المكتملة:**
1. ✅ commit Gate 0 (أمن)
2. ⏸️ `SESSION_HTTPS_ONLY` على TEST (تعليمات جاهزة)
3. ✅ commit Phase B (SEO تقني)

**القرار المعماري:** تطوير `modules/seo/` + `modules/web_marketing/` الموجودين — **لا** بناء module موازٍ.

**C1–C10:** راجع تقرير Architecture Review في المحادثة (2026-09-02) — DB changes مقترحة **بانتظار موافقة**.

**ما لم يبدأ بعد (Phase C code):**
- Scanner داخلي، Health Score، Page Inventory موحد، Schema Manager UI، Internal Linking، Local SEO NAP، AEO/GEO panel، AI provider abstraction

**Marketing/Content (Phase C-old / D):** copywriting، حملات، مقالات — **لا تبدأ حتى إكمال SEO Center**

---

### المرحلة D — Production Hardening (اختياري) 🔜

**الحالة:** لم يبدأ

| بند | الوصف | الحالة |
|-----|--------|--------|
| HMAC sync | `ONLINE_SYNC_REQUIRE_HMAC=true` بعد اختبار sync بين الطرفين | 🔜 |
| CWV ميداني | CrUX / Lighthouse على الصفحات العامة | 🔜 |
| AEO/GEO تنفيذ | FAQ حقيقي، `llms.txt`، صفحات حقائق — **بعد** Phase C | 🔜 |
| Default admin | تقييم/تغيير بيانات admin الافتراضية في Production | 🔜 تقرير A.5 موجود |

---

## مسار المنتج (منفصل عن خطة المهارات)

> **لا يغيّر ترتيب مراحل المهارات.** يُوثَّق هنا للسياق فقط.

| العمل | الحالة | ملاحظة |
|-------|--------|--------|
| شحن محفظة في إغلاق وردية الفندق | ✅ محلي | `shift_activity` + tests |
| UI بطاقة الحجز (collapsed + layout) | ✅ محلي | `booking_detail.html` |
| Folio labels (مطعم/مغسلة) | ⏸️/🔜 | قد يكون قيد التنفيذ — خارج مسار المهارات |

عند طلب تعديلات منتج: نفّذ في commits/product branches منفصلة؛ ارجع للمهارات بـ **«ارجع لخطة المهارات»**.

---

## المراجع

| الملف | الغرض |
|-------|--------|
| [project-context.md](./project-context.md) | بنية المشروع، modules، أمن، SEO gaps |
| [product-marketing-context.md](./product-marketing-context.md) | سياق التسويق — اقرأ قبل Phase C |
| [deploy/PHASE_A_SECURITY_MANIFEST.md](../deploy/PHASE_A_SECURITY_MANIFEST.md) | عزل commit الأمن |
| [deploy/enable_session_https_only_test.sh](../deploy/enable_session_https_only_test.sh) | تفعيل Secure cookies على TEST |
| `docs/roof-pos-marketing-features-ar.md` | ميزات المنتج بالعربية |
| `docs/ecommerce-single-store-roadmap.md` | roadmap ecommerce (منتج — خارج ترتيب المهارات) |
| `docs/saas-multivendor-roadmap.md` | roadmap SaaS (منتج — خارج ترتيب المهارات) |
| `.agents/skills/` | 44 مهارة Agent |

---

## سجل التحديثات

| التاريخ | التغيير |
|---------|---------|
| 2026-09-02 | Commits: `ada5788` (security) + `2237724` (SEO)؛ Phase C architecture review |
| 2026-09-02 | إنشاء `PROJECT_ROADMAP.md` — تجميع المراحل 0→D، Gate 0، القواعد، حالة Git |
| 2026-09-01 | Phase B مكتمل محلياً؛ Gate 0 staged |
| 2026-09-01 | Phase A + A.5 مكتمل؛ manifest أمن |
| 2026-08-30 | تثبيت 44 مهارة + ملفات سياق + تحليل Read-Only |

---

*عند إنجاز أي مرحلة: حدّث «ملخص الحالة»، تفاصيل المرحلة، و«سجل التحديثات» — دون إعادة ترتيب الخطة.*
