-- تصحيح استردادات كاش خاطئة — جلسة #28 (2026-09-03)
-- ⚠ يُفضّل تشغيل: python scripts/revert_shift28_wrong_refunds.py
--    (يعكس GL + يحدّث paid_amount + يرحّل الفائض للمحفظة)
-- هذا الملف للتشخيص اليدوي في phpMyAdmin فقط — لا ينفّذ UPDATE/DELETE تلقائياً.

-- ========== 1) تشخيص الاستردادات الخاطئة ==========
SELECT r.id, r.payment_id, p.booking_id, r.amount, r.payment_method_id, r.hotel_shift_id, r.created_at
FROM hotel_booking_payment_refunds r
JOIN hotel_booking_payments p ON p.id = r.payment_id
WHERE r.id IN (1, 2);

SELECT id, reference, paid_amount, payment_status, company_customer_id, customer_id
FROM hotel_bookings
WHERE id IN (5, 15);

SELECT id, idempotency_key, status, description_ar
FROM gl_journal_entries
WHERE idempotency_key IN ('hotel_booking_payment_refund:1', 'hotel_booking_payment_refund:2');

SELECT id, opening_cash, opening_bank, expected_cash, expected_bank, status
FROM hotel_shifts
WHERE id = 28;

-- ========== 2) المتوقع بعد التصحيح (قراءة فقط) ==========
-- جلسة 28: opening_cash 410 — بدون استردادات 6087 → expected_cash ≈ 410
-- (بالإضافة لحركات الدفع/المصروفات الأخرى في الجلسة)

-- ========== 3) تنفيذ ==========
-- استخدم السكربت Python على السيرفر:
--   cd /path/to/pos && python scripts/revert_shift28_wrong_refunds.py --dry-run
--   cd /path/to/pos && python scripts/revert_shift28_wrong_refunds.py --user-id 1
