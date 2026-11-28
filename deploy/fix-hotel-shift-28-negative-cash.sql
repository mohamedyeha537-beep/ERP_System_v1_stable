-- إصلاح فوري: جلسة فندق #28 — متوقع كاش سالب (-5677)
-- السبب: استرداد مغادرة 6070 + 17 كاش اليوم، بينما افتتاح الدرج 410 فقط.
--         الدفعة الأصلية 7840 (حجز زين #5) جُمعت في جلسة #6 يوم 31/8.
--
-- ✅ بعد رفع التحديث البرمجي (shift_handoff.py + shift_service.py):
--    عند الإقفال يُغذّى الدرج تلقائياً من خزينة الفندق إن كان المتوقع سالباً.
--    وعند أي استرداد مستقبلي تُسجَّل التغذية قبل الصرف.
--
-- بديل يدوي (قبل الرفع أو إن فشل التلقائي):
--    /pos/treasury/desk  →  تحويل 5677 من خزينة الفندق كاش (17) إلى استقبال كاش (24)

-- ========== 1) تشخيص (انسخ النتائج) ==========
SELECT id, status, opened_at, opening_cash, opening_bank
FROM hotel_shifts WHERE id = 28;

SELECT r.id, r.payment_id, p.booking_id, r.amount, r.reason, r.created_at, r.hotel_shift_id,
       pm.name_ar AS refund_via
FROM hotel_booking_payment_refunds r
JOIN hotel_booking_payments p ON p.id = r.payment_id
LEFT JOIN payment_methods pm ON pm.id = COALESCE(r.payment_method_id, p.payment_method_id)
WHERE r.hotel_shift_id = 28
ORDER BY r.id;

SELECT b.id, b.reference, b.guest_name, b.company_name, b.paid_amount, b.accommodation_total,
       b.booking_status, b.payment_status, b.checked_out_at
FROM hotel_bookings b
WHERE b.id IN (5, 15);

-- ========== 2) تحقق: لا تغذية مسجّلة للجلسة ==========
SELECT id, transfer_type, from_payment_method_id, to_payment_method_id, amount, note, created_at
FROM payment_transfers
WHERE created_at >= '2026-09-03 06:36:34'
  AND (
    (from_payment_method_id = 17 AND to_payment_method_id = 24)
    OR note LIKE '%6070%' OR note LIKE '%5677%'
  )
ORDER BY id;

-- ========== 3) إصلاح — فقط إن عجزت عن الواجهة ==========
-- يفترض: المبلغ 6070 sal خرج فعلاً من خزينة الفندق/الدرج ولم يُسجَّل تغذية.
-- INSERT يدوي بدون GL غير مُستحسن — استخدم الواجهة إن أمكن.

-- بعد التغذية 5677 المتوقع ≈ 0:
--   410 (افتتاح) + 5677 (تغذية) - 6087 (صرف استرداد) = 0

-- ========== 4) تحقق بعد الإصلاح ==========
-- أعد فتح /admin/hotel/shift#hotel-close-panel
-- يجب أن يصبح متوقع الكاش ≥ 0
