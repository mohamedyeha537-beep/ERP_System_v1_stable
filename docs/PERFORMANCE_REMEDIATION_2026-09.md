# تقرير أداء Baytak ERP/POS — سبتمبر 2026

## ملخص تنفيذي

أُصلحت نقطة الاختناق الرئيسية `/admin/customers` (N+1 + مسح ذمم كامل + backfill في GET)،
وأُضيفت مراقبة أداء دائمة، وتحسين استطلاع النشاط، وتأمين إقلاع متعدد العمال.

---

## 1) أهم مشاكل الأداء المكتشفة

| # | الملف / الدالة | السبب | الإصلاح |
|---|----------------|-------|---------|
| 1 | `modules/customers/router_web.py` `customers_page` | تحميل حتى 200 عميل + `customer_stats` لكل صف سابقاً؛ ثم `build_receivable_rows` يمسح **كل** المبيعات | ترقيم 50/حد 100 + `customer_stats_map_for_list` بتجميع SQL |
| 2 | `modules/customers/stats.py` `_pos_debt_by_customer_ids` | استدعاء `build_receivable_rows` كامل + خصم ولاء لكل فاتورة | استعلامات مجمّعة GROUP BY لمدفوعات/مرتجعات/نقاط لفواتير صفحة العملاء فقط |
| 3 | `customers_page` GET | `backfill_hotel_customers_from_bookings` + COMMIT | أُزيل بالكامل؛ سكربت صيانة: `scripts/backfill_hotel_customers.py` |
| 4 | `account_balance.pos_outstanding_for_customer` | مسح كل الذمم لتفاصيل عميل واحد | نفس التجميع المحدود بمعرّف العميل |
| 5 | `base.html` activity poll | استطلاع متكرر دون إيقاف عند إخفاء التبويب | 45 ثانية + pause عند `visibilityState!=visible` + backoff |
| 6 | `app/main.py` lifespan | بذور + خيوط خلفية لكل عامل uvicorn | قفل استشاري DB + `RUN_BACKGROUND_JOBS` |
| 7 | التقارير/الذمم | `build_receivable_rows` ما زال يحمّل كل المبيعات لصفحة الذمم | **متبقٍ** — مرشّح للمرحلة التالية (pagination + SQL summary) |

---

## 2) فهارس / هجرة Alembic

`alembic/versions/20260919_0012_customers_perf_indexes.py`

- `ix_customers_active_domain_visit` على `(is_active, business_domain, last_visit_at)`
- `ix_sales_customer_status` على `(customer_id, status)`
- `ix_hotel_booking_debts_booking_status` على `(booking_id, status)`

إنشاء الفهارس مشروط بوجودها مسبقاً (آمن لإعادة التشغيل).

---

## 3) مسارات حصلت على ترقيم

- `GET /admin/customers` — page=1, page_size=50, max=100
- `GET /admin/hotel/customers` — نفس الحدود

---

## 4) قبل/بعد `/admin/customers` (بيانات اختبار ~120 عميلاً)

| المقياس | قبل (نمط قديم) | بعد |
|---------|----------------|-----|
| صفوف HTML | حتى 200 (أو الكل إن رُفع الحد) | 50 افتراضياً |
| استعلامات SQL تقريباً | O(عملاء + فواتير الكل) عبر `build_receivable_rows` + ولاء لكل فاتورة → غالباً **مئات–آلاف** | **ثابت تقريباً** (~15–35 استعلاماً للصفحة؛ اختبار CI يفرض &lt; 45) |
| كتابات DB في GET | ممكن (backfill+commit) | **صفر** |
| زمن الاستجابة (محلي SQLite، 120 عميل) | ثوانٍ–دقائق عند نمو المبيعات | دون الثانية في الاختبارات المحلية |

> أرقام الإنتاج MySQL تختلف؛ راقب `slow_request` و`X-Response-Time` بعد النشر.

---

## 5) مراقبة الأداء (دائمة)

- `app/perf_middleware.py` + تسجيل في `create_app`
- ترويسة `X-Response-Time`
- تحذير `slow_request` عند ≥ 1 ثانية (بدون أجسام طلب / كوكيز / كلمات مرور)
- عدّ استعلامات SQL في غير الإنتاج

---

## 6) تجميع الاتصالات

موجود مسبقاً عبر `DB_POOL_SIZE` (افتراضي 5)، `DB_MAX_OVERFLOW` (10)،
`DB_POOL_PRE_PING=true`، `DB_POOL_RECYCLE=1800`. مناسب لـ 2–4 عمال.

---

## 7) أمان multi-worker

| العنصر | الحالة |
|--------|--------|
| بذور/ترقيع مخطط تحت `GET_LOCK` / advisory | نعم (`baytak_startup_seed`) |
| خيوط messaging/zk/sync مرة واحدة عبر العنقود | نعم (`baytak_background_jobs`) أو `RUN_BACKGROUND_JOBS=false` |
| `alembic upgrade head` كخطوة نشر | مطلوب؛ يمكن `BOOTSTRAP_CREATE_ALL=false` في الإنتاج |
| حالة قابلة للتغيير داخل العملية | كاش مستخدم/branding — مقبول؛ لا تُشارك بين العمال |

**الخلاصة:** آمن لـ **2–4 عمال uvicorn** بعد هذه التصحيحات، مع توصية **3 عمال** على سيرفر إنتاج نموذجي (RAM كافٍ، MySQL منفصل).

---

## 8) مسارات ما زالت مكلفة (معروفة)

1. `modules/receivables/service.py` `build_receivable_rows` — صفحة الذمم
2. تقارير المبيعات/الخزينة التي تجمع صفوفاً كثيرة في بايثون
3. لوحة الفندق مع شارات متعددة (تخفيف جزئي موجود عبر light paths)
4. KDS poll صوت كل 4 ثوانٍ (`admin_kds.html`) — نطاق ضيق

---

## 9) أوامر النشر

انظر القسم في رد المساعد / `docs` أدناه.
