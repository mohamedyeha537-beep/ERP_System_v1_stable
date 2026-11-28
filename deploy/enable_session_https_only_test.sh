#!/usr/bin/env bash
# فعّل SESSION_HTTPS_ONLY=true على سيرفر TEST فقط — لا يطبع أسرارًا.
# الاستخدام على السيرفر:
#   bash deploy/enable_session_https_only_test.sh
# ثم: sudo systemctl restart pos   (أو اسم خدمتك)
set -euo pipefail
ROOT="${1:-/home/posbaytak/pos_app}"
ENV_FILE="$ROOT/.env"
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: .env not found at $ENV_FILE" >&2
  exit 1
fi
# لا نطبع الملف — نحدّث المفتاح فقط
python3 - <<'PY' "$ENV_FILE"
from pathlib import Path
import sys
p = Path(sys.argv[1])
lines = p.read_text(encoding="utf-8", errors="replace").splitlines(True)
out, found = [], False
for line in lines:
    if line.strip().startswith("SESSION_HTTPS_ONLY="):
        out.append("SESSION_HTTPS_ONLY=true\n")
        found = True
    else:
        out.append(line)
if not found:
    out.append("\nSESSION_HTTPS_ONLY=true\n")
p.write_text("".join(out), encoding="utf-8")
print("OK: SESSION_HTTPS_ONLY=true written (value only; file not printed)")
PY
echo "Restart the app service, then verify:"
echo "  curl -sI https://pos.baytak.ly/auth/login | tr -d '\\r' | grep -i set-cookie"
echo "Expect: Secure (or secure) on pos_session cookie."
echo "Do NOT change baytak.baytak.ly (PRODUCTION) with this script."
