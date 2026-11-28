-- إصلاح حجوزات تحوّلت خطأً إلى NO_SHOW بينما النزيل ساكن/مدفوع
-- بعد الرفع الأفضل: من بطاقة الحجز اضغط «النزيل حضر — إعادة تسكين»
-- أو نفّذ SQL التالي بحذر (يستبدل المراجع إن لزم):

-- تشخيص
SELECT id, reference, guest_name, booking_status, check_in, check_out, room_id, amount_paid, total_amount
FROM hotel_bookings
WHERE booking_status = 'NO_SHOW'
  AND COALESCE(amount_paid, 0) > 0
ORDER BY id DESC
LIMIT 30;

-- مثال لمرجعين معروفين (عدّل المراجع حسب الحاجة):
-- UPDATE hotel_bookings
-- SET booking_status = 'CHECKED_IN',
--     checked_in_at = UTC_TIMESTAMP()
-- WHERE reference IN ('A93B09B1', '4F1057BA')
--   AND booking_status = 'NO_SHOW';
--
-- UPDATE hotel_rooms r
-- JOIN hotel_bookings b ON b.room_id = r.id
-- SET r.physical_status = 'OCCUPIED',
--     r.guest_name = b.guest_name
-- WHERE b.reference IN ('A93B09B1', '4F1057BA')
--   AND b.booking_status = 'CHECKED_IN';
