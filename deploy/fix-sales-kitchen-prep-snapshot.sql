-- إصلاح: Unknown column 'sales.kitchen_prep_snapshot_json'
-- يمنع فتح تفاصيل الحجوزات بعد نشر كود لقطة أمر التجهيز.
-- نفّذ من phpMyAdmin أو mysql CLI ثم أعد تشغيل التطبيق.
-- تجاهل Duplicate column إن ظهر.

ALTER TABLE sales
  ADD COLUMN kitchen_prep_snapshot_json TEXT NULL;

ALTER TABLE sales
  ADD COLUMN kitchen_prep_snapshot_at DATETIME NULL;
