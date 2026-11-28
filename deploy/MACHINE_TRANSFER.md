# نقل المشروع إلى جهاز آخر (مع قاعدة بيانات جاهزة للاستيراد)

دليل عملي لنقل `pos2` من جهاز Windows إلى جهاز Windows جديد عندما الذاكرة/الأداء على الجهاز الحالي ضعيفان.

---

## ماذا تنقل؟ وماذا لا تنقل؟

### انقل (ضروري)

| العنصر | أين | ملاحظة |
|--------|-----|--------|
| مجلد المشروع كامل | `pos2\` | عبر Git clone **أو** نسخ المجلد |
| ملف `.env` | جذر المشروع | **لا يُرفع إلى Git** — انسخه يدوياً |
| ملف SQL للاستيراد | `pos2-transfer-pack\` على سطح المكتب | جاهز للاستيراد |

### لا تنقل (أعِد إنشاؤها على الجهاز الجديد)

- `.venv\` — بيئة Python محلية؛ أنشئها من جديد
- `__pycache__\` و `.pytest_cache\`
- مجلدات مؤقتة كبيرة إن وُجدت

### حزمة النقل الجاهزة على هذا الجهاز

المسار:

`C:\Users\PIXEL\Desktop\pos2-transfer-pack\`

محتوياتها المتوقعة:

- `pos-backup-IMPORT-ME.sql` — **أحدث** نسخة من القاعدة المحلية الحالية (استخدمها أولاً)
- `pos-backup-from-production-20260929.sql` — نسخة الإنتاج إن وُجدت
- `.env` + `.env.example`

انسخ هذه الحزمة مع المشروع إلى USB / قرص خارجي / سحابة خاصة.

---

## أ) على الجهاز الحالي (قبل النقل)

1. أوقف العمل الثقيل على النظام إن أمكن.
2. صدّر نسخة حديثة (إن لم تكن الحزمة محدّثة):

```powershell
cd C:\Users\PIXEL\OneDrive\Desktop\pos2
$env:PYTHONHOME=$null; $env:PYTHONPATH=$null
$env:PATH = ($env:PATH -split ';' | Where-Object { $_ -notmatch 'ZKBioTime' }) -join ';'
.\.venv\Scripts\python.exe -c "from modules.backup.service import make_backup; print(make_backup())"
```

3. انسخ الملف الناتج من `backups\` إلى حزمة النقل باسم واضح مثل `pos-backup-IMPORT-ME.sql`.
4. انسخ `.env` إلى نفس الحزمة.
5. انقل إلى الجهاز الجديد أحد الخيارين:
   - **مفضّل:** `git clone` للمستودع ثم انسخ فقط `.env` + ملف `.sql`
   - **بديل:** انسخ مجلد `pos2` بالكامل (بدون `.venv`) + حزمة النقل

---

## ب) على الجهاز الجديد — المتطلبات

1. **Python 3.10+** (يفضّل 3.11/3.12)
2. **XAMPP** مع MySQL شغّال (أو MySQL 8 كامل)
   - افتح XAMPP Control Panel → Start بجانب MySQL
3. مساحة قرص كافية (≥ 2× حجم ملف SQL)
4. Git (إن كنت تستنسخ من المستودع)

يفضّل MySQL 8 لأن بعض الـ dumps تستخدم `utf8mb4_0900_ai_ci`. التطبيق يعيد كتابة collation عند الاستعادة، لكن MySQL 8 أقل مشاكل.

---

## ج) تثبيت المشروع على الجهاز الجديد

### 1) وضع الكود

```powershell
# مثال: استنساخ
cd $env:USERPROFILE\Desktop
git clone <URL-المستودع> pos2
cd pos2
```

أو انسخ المجلد يدوياً إلى مثلاً `C:\Users\<YOU>\Desktop\pos2`.

### 2) نسخ الإعدادات وملف القاعدة

```powershell
Copy-Item "D:\pos2-transfer-pack\.env" ".\.env" -Force
# ضع ملف SQL في مكان ثابت، مثلاً:
# .\backups\pos-backup-IMPORT-ME.sql
# أو أبقِه في Downloads
```

عدّل في `.env` إن لزم:

```env
DATABASE_URL=mysql+pymysql://pos_user:pos_local_dev@127.0.0.1:3306/pos_db?charset=utf8mb4
MYSQL_BIN=C:\xampp\mysql\bin
POS_PORT=8011
```

- غيّر `MYSQL_BIN` إذا مسار XAMPP مختلف.
- `PUBLIC_BASE_URL` اتركه فارغاً محلياً أو ضع رابط الجهاز الجديد لاحقاً.

### 3) بيئة Python

```powershell
cd مسار\pos2
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 4) تهيئة مستخدم/قاعدة MySQL (مرة واحدة)

إن لم تكن `pos_db` / `pos_user` موجودين:

```powershell
.\.venv\Scripts\python.exe tools\setup_mysql_xampp.py --all
```

(أو راجع `deploy/mysql-xampp-windows.md`)

بديل سريع عبر mysql:

```bat
C:\xampp\mysql\bin\mysql.exe -u root -e "CREATE DATABASE IF NOT EXISTS pos_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; CREATE USER IF NOT EXISTS 'pos_user'@'localhost' IDENTIFIED BY 'pos_local_dev'; CREATE USER IF NOT EXISTS 'pos_user'@'127.0.0.1' IDENTIFIED BY 'pos_local_dev'; GRANT ALL ON pos_db.* TO 'pos_user'@'localhost'; GRANT ALL ON pos_db.* TO 'pos_user'@'127.0.0.1'; FLUSH PRIVILEGES;"
```

### 5) استيراد القاعدة (الخطوة الأهم)

**الطريقة الموصى بها** (تعيد كتابة SQL وتطبّق ترقيع المخطط تلقائياً):

```powershell
$env:PYTHONHOME=$null; $env:PYTHONPATH=$null
$env:PATH = ($env:PATH -split ';' | Where-Object { $_ -notmatch 'ZKBioTime' }) -join ';'
.\.venv\Scripts\python.exe -c "from pathlib import Path; from modules.backup.service import restore_from_sql; print(restore_from_sql(Path(r'C:\Users\YOU\Desktop\pos2-transfer-pack\pos-backup-IMPORT-ME.sql')))"
```

بديل بنفس أدوات المشروع:

```powershell
.\.venv\Scripts\python.exe tools\import_live_mysql_backup.py --all --source "C:\Users\YOU\Desktop\pos2-transfer-pack\pos-backup-IMPORT-ME.sql"
```

الاستعادة قد تستغرق عدة دقائق. لا تغلق النافذة.

### 6) تشغيل السيرفر

```powershell
$env:PYTHONHOME=$null; $env:PYTHONPATH=$null
$env:PATH = ($env:PATH -split ';' | Where-Object { $_ -notmatch 'ZKBioTime' }) -join ';'
.\.venv\Scripts\python.exe run.py
```

افتح: **http://127.0.0.1:8011/**  
(إذا `.env` فيه `POS_PORT=8012` فاستخدم ذلك المنفذ)

سجّل دخولاً بنفس مستخدمي القاعدة المستوردة (ليس بالضرورة `admin` الافتراضي إن كانت النسخة من الإنتاج).

---

## د) تعليمات للوكيل (Cursor Agent) على الجهاز الجديد

الصق هذا في أول محادثة بعد فتح المشروع:

```
افتح مشروع pos2 على هذا الجهاز من الصفر:
1) تأكد أن MySQL (XAMPP) يعمل وأن .env موجود مع DATABASE_URL و MYSQL_BIN.
2) أنشئ .venv وثبّت requirements.txt إن لم تكن موجودة.
3) استورد القاعدة من ملف SQL في حزمة النقل (أو المسار الذي أحدده) عبر restore_from_sql أو tools/import_live_mysql_backup.py --all --source "...".
4) شغّل run.py بنفسك بعد الاستيراد وتأكد أن http://127.0.0.1:8011/ يرد 200.
5) لا تطلب مني إعادة تشغيل السيرفر — أنت تعيد تشغيله بنفسك (قاعدة restart-server-yourself).
لا تنسخ .venv من الجهاز القديم.
```

---

## هـ) تحقق سريع بعد النقل

- [ ] MySQL أخضر في XAMPP
- [ ] `.env` موجود وفيها `DATABASE_URL` و `MYSQL_BIN`
- [ ] `.venv` جديد و `pip install -r requirements.txt` نجح
- [ ] استيراد SQL انتهى بدون خطأ
- [ ] `run.py` يعمل والصفحة الرئيسية 200
- [ ] تسجيل الدخول وعرض الحجوزات/المبيعات يظهر بيانات حقيقية

---

## و) مشاكل شائعة

| العرض | الحل |
|--------|------|
| `mysql` / `mysqldump` غير موجود | عيّن `MYSQL_BIN=C:\xampp\mysql\bin` في `.env` |
| `Unknown collation ...0900...` | حدّث إلى MySQL 8 أو استخدم `restore_from_sql` (يعيد الكتابة تلقائياً) |
| `max_allowed_packet` | في `my.ini` زد `max_allowed_packet=512M` ثم أعد تشغيل MySQL |
| منفذ مشغول | غيّر `POS_PORT` أو أوقف العملية على 8011/8012 |
| Python يفشل بسبب ZKBioTime | امسح `PYTHONHOME`/`PYTHONPATH` ونقّ مسار PATH من ZKBioTime قبل التشغيل |
| الذاكرة ضعيفة أثناء الاستيراد | أغلق المتصفح/البرامج الثقيلة؛ الاستيراد عبر سطر الأوامر أخف من phpMyAdmin |

---

## ز) ملخص مسار سريع (نسخ للصق)

```powershell
# على الجهاز الجديد — بعد نسخ المشروع + حزمة النقل
cd C:\Users\YOU\Desktop\pos2
Copy-Item C:\Users\YOU\Desktop\pos2-transfer-pack\.env .\.env -Force
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# تأكد أن MySQL في XAMPP يعمل
.\.venv\Scripts\python.exe tools\setup_mysql_xampp.py --all
$env:PYTHONHOME=$null; $env:PYTHONPATH=$null
.\.venv\Scripts\python.exe -c "from pathlib import Path; from modules.backup.service import restore_from_sql; print(restore_from_sql(Path(r'C:\Users\YOU\Desktop\pos2-transfer-pack\pos-backup-IMPORT-ME.sql')))"
.\.venv\Scripts\python.exe run.py
```
