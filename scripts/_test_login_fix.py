import os
import re

from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "sqlite:///./tests/test.db")
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")

from app.main import create_app

c = TestClient(create_app())
r1 = c.get("/auth/login")
m = re.search(r'name="csrf_token" value="([^"]+)"', r1.text)
tok = m.group(1) if m else ""
r2 = c.post(
    "/auth/login",
    data={"csrf_token": tok, "username": "", "password": ""},
)
print("empty", r2.status_code, "json" in (r2.headers.get("content-type") or ""))
print("error msg", "أدخل" in r2.text)
r3 = c.post(
    "/auth/login",
    data={"csrf_token": tok, "username": "admin", "password": "admin123"},
    follow_redirects=False,
)
print("admin", r3.status_code, r3.headers.get("location"))
