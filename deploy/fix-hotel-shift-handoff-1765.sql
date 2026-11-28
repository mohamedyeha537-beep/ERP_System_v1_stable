-- إصلاح فوري: تسليم كاش الخزينة 1765 → 265
-- السبب: استرداد محفظة 1500 خصم رصيد الاستقبال (265 صحيح) دون تحديث إقفال الجلسة.
-- نفّذ في phpMyAdmin على قاعدة pos.baytak.ly (بعد نسخة احتياطية سريعة إن أمكن).

-- ========== 1) تشخيص (انسخ النتائج إن احتجت) ==========
SELECT id, expected_cash, counted_cash, cash_difference, total_expenses, treasury_handoff_at
FROM hotel_shifts
WHERE status IN ('CLOSED', 'closed')
  AND treasury_handoff_at IS NULL
  AND (counted_cash = 1765.000 OR expected_cash = 1765.000 OR counted_cash = 1765 OR expected_cash = 1765)
ORDER BY id DESC;

SELECT id, amount, expense_category, hotel_shift_id, created_at, supplier
FROM purchases
WHERE expense_category LIKE 'استرداد محفظة%'
  AND amount = 1500.000
ORDER BY id DESC
LIMIT 10;

-- ========== 2) الإصلاح ==========
-- اربط قيد الاسترداد 1500 بأحدث جلسة معلّقة بقيمة 1765
UPDATE purchases p
JOIN (
  SELECT id AS shift_id
  FROM hotel_shifts
  WHERE status IN ('CLOSED', 'closed')
    AND treasury_handoff_at IS NULL
    AND (counted_cash IN (1765.000, 1765) OR expected_cash IN (1765.000, 1765))
  ORDER BY id DESC
  LIMIT 1
) s
SET p.hotel_shift_id = s.shift_id
WHERE p.expense_category LIKE 'استرداد محفظة%'
  AND p.amount = 1500.000
  AND (p.hotel_shift_id IS NULL OR p.hotel_shift_id = s.shift_id);

UPDATE hotel_shifts
SET expected_cash = 265.000,
    counted_cash = 265.000,
    cash_difference = 0.000,
    total_expenses = GREATEST(COALESCE(total_expenses, 0), 1500.000)
WHERE status IN ('CLOSED', 'closed')
  AND treasury_handoff_at IS NULL
  AND (counted_cash IN (1765.000, 1765) OR expected_cash IN (1765.000, 1765));

-- ========== 3) تحقق ==========
SELECT id, expected_cash, counted_cash, cash_difference, total_expenses, treasury_handoff_at
FROM hotel_shifts
WHERE status IN ('CLOSED', 'closed')
  AND treasury_handoff_at IS NULL
ORDER BY id DESC
LIMIT 5;
