"""Internal SEO Scanner — يفحص فقط URLs من Page Registry على الـpublic host المسموح."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urljoin, urlparse
from urllib.request import Request

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.common.safe_http import open_safe_http
from modules.seo.config import seo_config
from modules.seo.health_score import aggregate_health, page_score_from_issues
from modules.seo.models import SeoCrawlRun, SeoIssue, SeoPage
from modules.seo.page_registry import list_registry_pages, resolve_public_base, sitemap_url_set

INTERNAL_SCANNER_AGENT = "internal_scanner"
OWNER_PREFIX = "[src:internal_scanner]"

FetchFn = Callable[[str], tuple[int, str, str]]


class ConcurrentScanError(Exception):
    def __init__(self, message: str = "يوجد فحص SEO داخلي قيد التشغيل حالياً."):
        super().__init__(message)
        self.message = message


class ScannerConfigError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _PageHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title_parts: list[str] = []
        self._in_title = False
        self._in_h1 = False
        self.h1_parts: list[str] = []
        self.h1_count = 0
        self.meta: dict[str, str] = {}
        self.canonical: str | None = None
        self.og: dict[str, str] = {}
        self.json_ld_raw: list[str] = []
        self._in_ld = False
        self._ld_buf: list[str] = []
        self.images: list[dict[str, str]] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
            self.h1_count += 1
        elif tag == "meta":
            name = (ad.get("name") or ad.get("property") or "").lower()
            content = ad.get("content") or ""
            if name == "description":
                self.meta["description"] = content
            elif name == "robots":
                self.meta["robots"] = content
            elif name.startswith("og:"):
                self.og[name] = content
        elif tag == "link" and (ad.get("rel") or "").lower() == "canonical":
            self.canonical = ad.get("href") or None
        elif tag == "script":
            t = (ad.get("type") or "").lower()
            if t == "application/ld+json":
                self._in_ld = True
                self._ld_buf = []
        elif tag == "img":
            self.images.append({"src": ad.get("src") or "", "alt": ad.get("alt", "")})
        elif tag == "a":
            href = (ad.get("href") or "").strip()
            if href:
                self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False
        elif tag == "script" and self._in_ld:
            self._in_ld = False
            self.json_ld_raw.append("".join(self._ld_buf))

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._in_h1:
            self.h1_parts.append(data)
        if self._in_ld:
            self._ld_buf.append(data)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fingerprint(issue_type: str, target: str = "") -> str:
    return f"{issue_type}|{(target or '').strip()}"


def _issue_fp_from_row(issue: SeoIssue) -> str:
    desc = issue.description or ""
    m = re.match(r"^#fp:([^\n]+)\n?", desc)
    if m:
        return m.group(1).strip()
    return _fingerprint(issue.issue_type, (issue.current_value or "")[:200])


def _owned_internal_issues(db: Session, env: str) -> list[SeoIssue]:
    """Issues التي يملكها internal_scanner فقط (عبر crawl_run.agent_name)."""
    rows = db.execute(
        select(SeoIssue, SeoCrawlRun)
        .join(SeoCrawlRun, SeoIssue.crawl_run_id == SeoCrawlRun.id)
        .where(
            SeoIssue.environment == env,
            SeoCrawlRun.agent_name == INTERNAL_SCANNER_AGENT,
        )
    ).all()
    return [iss for iss, _crawl in rows]


def has_running_internal_scan(db: Session, env: str | None = None) -> bool:
    env = env or seo_config()["environment"]
    row = db.scalars(
        select(SeoCrawlRun)
        .where(
            SeoCrawlRun.environment == env,
            SeoCrawlRun.agent_name == INTERNAL_SCANNER_AGENT,
            SeoCrawlRun.status == "running",
        )
        .limit(1)
    ).first()
    return row is not None


def last_successful_internal_scan(db: Session, env: str | None = None) -> SeoCrawlRun | None:
    env = env or seo_config()["environment"]
    return db.scalars(
        select(SeoCrawlRun)
        .where(
            SeoCrawlRun.environment == env,
            SeoCrawlRun.agent_name == INTERNAL_SCANNER_AGENT,
            SeoCrawlRun.status == "completed",
        )
        .order_by(SeoCrawlRun.id.desc())
        .limit(1)
    ).first()


def _default_fetch(url: str, *, allowed_host: str, allow_http: bool) -> tuple[int, str, str]:
    req = Request(url, headers={"User-Agent": "BaytakInternalSEOScanner/1.0"})
    with open_safe_http(
        req,
        timeout=12,
        allow_http=allow_http,
        allowed_hosts=frozenset({allowed_host.lower()}),
    ) as resp:
        status = int(getattr(resp, "status", None) or resp.getcode() or 0)
        final_url = str(getattr(resp, "geturl", lambda: url)())
        charset = "utf-8"
        ctype = (resp.headers.get("Content-Type") or "") if hasattr(resp, "headers") else ""
        if "charset=" in ctype.lower():
            charset = ctype.lower().split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
        raw = resp.read(1_500_000)
        try:
            body = raw.decode(charset, errors="replace")
        except LookupError:
            body = raw.decode("utf-8", errors="replace")
        return status, body, final_url


def _assert_registry_url(url: str, *, public_base: str, allowed_host: str) -> None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host != allowed_host.lower():
        raise ValueError(f"host غير مسموح للفحص: {host}")
    base_host = (urlparse(public_base).hostname or "").lower()
    if host != base_host:
        raise ValueError("URL خارج public base URL")
    if parsed.scheme not in ("http", "https"):
        raise ValueError("scheme غير مسموح")


def _upsert_page(db: Session, env: str, reg: dict[str, Any], parsed: _PageHTMLParser, status: int) -> SeoPage:
    url = reg["url"]
    row = db.scalars(
        select(SeoPage).where(SeoPage.environment == env, SeoPage.url == url).limit(1)
    ).first()
    title = "".join(parsed.title_parts).strip() or reg.get("title")
    desc = parsed.meta.get("description") or reg.get("description")
    h1 = "".join(parsed.h1_parts).strip() or reg.get("h1")
    canonical = parsed.canonical or reg.get("canonical")
    robots = (parsed.meta.get("robots") or "").lower()
    indexable = reg.get("indexable", True)
    if "noindex" in robots:
        indexable = False
    now = _utcnow()
    if row is None:
        row = SeoPage(
            environment=env,
            page_type=str(reg.get("page_type") or "page")[:40],
            entity_type=(reg.get("entity_type") or None),
            entity_id=reg.get("entity_id"),
            url=url[:500],
            title=(title or None)[:255] if title else None,
            meta_description=(desc or None)[:500] if desc else None,
            h1=(h1 or None)[:255] if h1 else None,
            canonical_url=(canonical or None)[:500] if canonical else None,
            status_code=status,
            indexable=bool(indexable),
            language=str(reg.get("language") or "ar")[:10],
            last_scanned_at=now,
        )
        db.add(row)
        db.flush()
    else:
        row.page_type = str(reg.get("page_type") or row.page_type)[:40]
        row.entity_type = reg.get("entity_type") or row.entity_type
        row.entity_id = reg.get("entity_id") if reg.get("entity_id") is not None else row.entity_id
        row.title = (title or None)[:255] if title else row.title
        row.meta_description = (desc or None)[:500] if desc else row.meta_description
        row.h1 = (h1 or None)[:255] if h1 else row.h1
        row.canonical_url = (canonical or None)[:500] if canonical else row.canonical_url
        row.status_code = status
        row.indexable = bool(indexable)
        row.last_scanned_at = now
    return row


def _upsert_owned_issue(
    db: Session,
    *,
    env: str,
    crawl: SeoCrawlRun,
    page: SeoPage,
    owned: dict[str, SeoIssue],
    issue_type: str,
    severity: str,
    title: str,
    description: str,
    current_value: str | None,
    recommended_value: str | None,
    target: str = "",
    seen_fps: set[str],
) -> None:
    fp = _fingerprint(issue_type, target)
    seen_fps.add(fp)
    body = f"#fp:{fp}\n{OWNER_PREFIX}\n{description}"
    existing = owned.get(fp)
    if existing is not None:
        if existing.status in ("resolved", "reopened", "open"):
            if existing.status == "resolved":
                existing.status = "reopened"
                existing.resolved_at = None
            else:
                existing.status = "open"
        existing.severity = severity[:20]
        existing.title = title[:255]
        existing.description = body
        existing.current_value = current_value
        existing.recommended_value = recommended_value
        existing.crawl_run_id = crawl.id
        existing.page_id = page.id
        return
    row = SeoIssue(
        environment=env,
        crawl_run_id=crawl.id,
        page_id=page.id,
        severity=severity[:20],
        issue_type=issue_type[:60],
        title=title[:255],
        description=body,
        current_value=current_value,
        recommended_value=recommended_value,
        status="open",
    )
    db.add(row)
    owned[fp] = row


def _analyze_page(
    db: Session,
    *,
    env: str,
    crawl: SeoCrawlRun,
    reg: dict[str, Any],
    page: SeoPage,
    status: int,
    html: str,
    final_url: str,
    owned: dict[str, SeoIssue],
    seen_fps: set[str],
    main_sitemap: set[str],
    products_sitemap: set[str],
    rooms_sitemap: set[str],
    fetch_fn: FetchFn | None,
    allowed_host: str,
    allow_http: bool,
    public_base: str,
) -> list[str]:
    """يُرجع قائمة issue_types المكتشفة لهذه الصفحة."""
    found_types: list[str] = []
    parser = _PageHTMLParser()
    try:
        parser.feed(html or "")
    except Exception:  # noqa: BLE001
        pass

    title = "".join(parser.title_parts).strip()
    desc = (parser.meta.get("description") or "").strip()
    h1 = "".join(parser.h1_parts).strip()
    robots = (parser.meta.get("robots") or "").lower()
    expected_canonical = (reg.get("canonical") or reg.get("url") or "").rstrip("/")
    actual_canonical = (parser.canonical or "").strip()
    if actual_canonical and not actual_canonical.startswith("http"):
        actual_canonical = urljoin(public_base + "/", actual_canonical)

    def add(
        issue_type: str,
        severity: str,
        title_ar: str,
        description: str,
        current: str | None = None,
        recommended: str | None = None,
        target: str = "",
    ) -> None:
        found_types.append(issue_type)
        _upsert_owned_issue(
            db,
            env=env,
            crawl=crawl,
            page=page,
            owned=owned,
            issue_type=issue_type,
            severity=severity,
            title=title_ar,
            description=description,
            current_value=current,
            recommended_value=recommended,
            target=target,
            seen_fps=seen_fps,
        )

    if status >= 400 or status == 0:
        add(
            "http_status",
            "critical",
            "حالة HTTP غير ناجحة",
            f"الاستجابة {status} لـ {reg['url']}",
            current=str(status),
            recommended="200",
        )

    if not title:
        add(
            "missing_title",
            "critical",
            "عنوان الصفحة مفقود",
            "لا يوجد <title>",
            recommended=reg.get("title") or "أضف عنواناً",
        )

    if not desc:
        add(
            "missing_description",
            "high",
            "وصف meta مفقود",
            "لا يوجد meta description",
            recommended=reg.get("description") or "أضف وصفاً",
        )

    if not h1:
        add(
            "missing_h1",
            "medium",
            "H1 مفقود",
            "لا يوجد عنصر H1",
            recommended=reg.get("h1") or "أضف H1",
        )

    if actual_canonical and expected_canonical:
        if actual_canonical.rstrip("/") != expected_canonical.rstrip("/"):
            add(
                "canonical_mismatch",
                "high",
                "عدم تطابق Canonical",
                "canonical يختلف عن المتوقع",
                current=actual_canonical,
                recommended=expected_canonical,
                target="canonical",
            )
    elif not actual_canonical and reg.get("indexable", True):
        add(
            "canonical_mismatch",
            "medium",
            "Canonical مفقود",
            "لا يوجد link rel=canonical",
            recommended=expected_canonical,
            target="canonical_missing",
        )

    if reg.get("indexable", True) and "noindex" in robots:
        add(
            "indexability",
            "high",
            "صفحة مفهرسة متوقعة تحمل noindex",
            f"robots={robots}",
            current=robots,
            recommended="index,follow",
        )
    if not reg.get("indexable", True) and "noindex" not in robots and robots:
        add(
            "robots_meta",
            "low",
            "robots meta غير متسق مع indexability",
            f"robots={robots}",
            current=robots,
        )
    elif not robots and reg.get("indexable", True):
        # ليس خطأ حرجاً — نتخطى أو low
        pass

    if not parser.og.get("og:title") and not parser.og.get("og:image"):
        add(
            "missing_og",
            "medium",
            "Open Graph ناقص",
            "لا يوجد og:title أو og:image",
        )

    # JSON-LD
    for raw in parser.json_ld_raw:
        try:
            data = json.loads(raw)
            if not isinstance(data, (dict, list)):
                raise ValueError("schema root must be object/array")
        except Exception as exc:  # noqa: BLE001
            add(
                "invalid_schema",
                "high",
                "JSON-LD غير صالح",
                str(exc)[:200],
                current=(raw or "")[:300],
                target=str(hash(raw[:80])),
            )

    for i, img in enumerate(parser.images):
        alt = img.get("alt")
        if alt is None or str(alt).strip() == "":
            # HTMLParser: missing alt attr vs empty — نستخدم "" كافتراضي عند الغياب
            if "alt" not in img or img.get("alt") == "":
                # فقط إذا كان المفتاح موجوداً كسلسلة فارغة من parser — parser دائماً يضع alt
                src = (img.get("src") or "")[:120]
                add(
                    "image_alt",
                    "medium",
                    "صورة بدون alt",
                    "img بدون نص بديل",
                    current=src,
                    target=src or str(i),
                )

    # sitemap inclusion (للصفحات المتوقع إدراجها)
    url = reg["url"]
    bucket = reg.get("sitemap_bucket")
    if bucket == "main" and url not in main_sitemap:
        add(
            "sitemap_inclusion",
            "medium",
            "غير مدرج في sitemap الرئيسي",
            url,
            current=url,
            target="main",
        )
    if bucket == "products" and url not in products_sitemap:
        add(
            "sitemap_inclusion",
            "medium",
            "غير مدرج في sitemap المنتجات",
            url,
            current=url,
            target="products",
        )
    if bucket == "rooms" and url not in rooms_sitemap:
        add(
            "sitemap_inclusion",
            "medium",
            "غير مدرج في sitemap الغرف",
            url,
            current=url,
            target="rooms",
        )

    # روابط داخلية مكسورة (عيّنة محدودة)
    checked = 0
    for href in parser.links:
        if checked >= 12:
            break
        if href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:"):
            continue
        abs_link = urljoin(url, href)
        parsed = urlparse(abs_link)
        if (parsed.hostname or "").lower() != allowed_host.lower():
            continue
        path = parsed.path or "/"
        if path.startswith(("/static", "/uploads", "/admin", "/api", "/pos", "/auth")):
            continue
        checked += 1
        try:
            _assert_registry_url(abs_link, public_base=public_base, allowed_host=allowed_host)
            if fetch_fn is not None:
                st, _, _ = fetch_fn(abs_link)
            else:
                st, _, _ = _default_fetch(
                    abs_link, allowed_host=allowed_host, allow_http=allow_http
                )
            if st >= 400:
                add(
                    "broken_internal_link",
                    "high",
                    "رابط داخلي مكسور",
                    f"الرابط أعاد {st}",
                    current=abs_link,
                    target=abs_link,
                )
        except Exception:  # noqa: BLE001
            add(
                "broken_internal_link",
                "high",
                "رابط داخلي غير قابل للفحص/مكسور",
                "فشل جلب الرابط الداخلي",
                current=abs_link,
                target=abs_link,
            )

    return found_types


def run_internal_seo_scan(
    db: Session,
    *,
    fetch_fn: FetchFn | None = None,
) -> SeoCrawlRun:
    """تشغيل فحص داخلي واحد. يرفض التوازي. لا يقبل URLs من الخارج."""
    cfg = seo_config()
    env = cfg["environment"]
    if has_running_internal_scan(db, env):
        raise ConcurrentScanError()

    public_base = resolve_public_base(db)
    if not public_base.startswith("http"):
        raise ScannerConfigError(
            "PUBLIC_BASE_URL / SEO_PUBLIC_BASE_URL غير مضبوط — لا يمكن تشغيل الفحص."
        )
    allowed_host = (urlparse(public_base).hostname or "").lower()
    if not allowed_host:
        raise ScannerConfigError("تعذر استخراج host من public base URL.")
    allow_http = public_base.startswith("http://")

    crawl = SeoCrawlRun(
        environment=env,
        agent_name=INTERNAL_SCANNER_AGENT,
        status="running",
        started_at=_utcnow(),
        pages_scanned=0,
        issues_found=0,
    )
    db.add(crawl)
    db.flush()

    owned_list = _owned_internal_issues(db, env)
    owned: dict[str, SeoIssue] = {}
    for iss in owned_list:
        owned[_issue_fp_from_row(iss)] = iss

    registry = list_registry_pages(db)
    main_sm = sitemap_url_set(db, "main")
    prod_sm = sitemap_url_set(db, "products")
    room_sm = sitemap_url_set(db, "rooms")

    seen_fps: set[str] = set()
    pages_ok = 0
    indexable_n = 0
    noindex_n = 0
    issue_types_all: set[str] = set()
    page_ids_scanned: list[int] = []
    errors: list[str] = []

    try:
        for reg in registry:
            url = reg["url"]
            try:
                _assert_registry_url(url, public_base=public_base, allowed_host=allowed_host)
                if fetch_fn is not None:
                    status, html, final_url = fetch_fn(url)
                else:
                    status, html, final_url = _default_fetch(
                        url, allowed_host=allowed_host, allow_http=allow_http
                    )
                # منع redirect خارج الـhost (open_safe_http يتحقق؛ نعيد التحقق)
                final_host = (urlparse(final_url).hostname or "").lower()
                if final_host and final_host != allowed_host:
                    raise ValueError(f"redirect إلى host غير مسموح: {final_host}")

                parser = _PageHTMLParser()
                try:
                    parser.feed(html or "")
                except Exception:  # noqa: BLE001
                    pass
                page = _upsert_page(db, env, reg, parser, status)
                page_ids_scanned.append(page.id)
                if page.indexable:
                    indexable_n += 1
                else:
                    noindex_n += 1

                types = _analyze_page(
                    db,
                    env=env,
                    crawl=crawl,
                    reg=reg,
                    page=page,
                    status=status,
                    html=html,
                    final_url=final_url,
                    owned=owned,
                    seen_fps=seen_fps,
                    main_sitemap=main_sm,
                    products_sitemap=prod_sm,
                    rooms_sitemap=room_sm,
                    fetch_fn=fetch_fn,
                    allowed_host=allowed_host,
                    allow_http=allow_http,
                    public_base=public_base,
                )
                issue_types_all.update(types)
                pages_ok += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url}: {exc}")
                # سجّل صفحة مع خطأ إن أمكن
                try:
                    empty = _PageHTMLParser()
                    page = _upsert_page(db, env, reg, empty, 0)
                    page_ids_scanned.append(page.id)
                    _upsert_owned_issue(
                        db,
                        env=env,
                        crawl=crawl,
                        page=page,
                        owned=owned,
                        issue_type="http_status",
                        severity="critical",
                        title="فشل فحص الصفحة",
                        description=str(exc)[:500],
                        current_value=str(exc)[:200],
                        recommended_value="200",
                        target="fetch_error",
                        seen_fps=seen_fps,
                    )
                    issue_types_all.add("http_status")
                except Exception:  # noqa: BLE001
                    pass

        # أغلق المشاكل المملوكة التي اختفت — فقط internal_scanner
        for fp, iss in list(owned.items()):
            if fp in seen_fps:
                continue
            if iss.status in ("open", "reopened"):
                iss.status = "resolved"
                iss.resolved_at = _utcnow()
                iss.crawl_run_id = crawl.id

        open_owned = [
            i
            for i in _owned_internal_issues(db, env)
            if i.status in ("open", "reopened") and i.page_id in set(page_ids_scanned)
        ]
        sev_counts: dict[str, int] = {"critical": 0, "high": 0, "medium": 0, "low": 0}
        for i in open_owned:
            sev = (i.severity or "medium").lower()
            if sev not in sev_counts:
                sev = "medium"
            sev_counts[sev] += 1

        health = aggregate_health(
            pages_scanned=pages_ok,
            severity_counts=sev_counts,
            issue_types_present=issue_types_all,
            indexable_pages=indexable_n,
            noindex_pages=noindex_n,
        )
        health["page_ids"] = page_ids_scanned
        health["errors"] = errors[:50]
        health["scanned_at"] = _utcnow().isoformat()

        crawl.pages_scanned = pages_ok
        crawl.issues_found = sum(sev_counts.values())
        crawl.status = "completed"
        crawl.finished_at = _utcnow()
        crawl.raw_summary_json = json.dumps(health, ensure_ascii=False)
        if errors:
            crawl.error_message = "; ".join(errors[:5])[:500]
        db.flush()
        return crawl
    except Exception as exc:
        crawl.status = "failed"
        crawl.finished_at = _utcnow()
        crawl.error_message = str(exc)[:500]
        db.flush()
        raise


def health_from_last_scan(db: Session, env: str | None = None) -> dict[str, Any]:
    crawl = last_successful_internal_scan(db, env)
    if crawl is None:
        return {
            "scanned": False,
            "message": "Not scanned yet",
            "overall_score": None,
            "last_crawl": None,
        }
    data: dict[str, Any] = {}
    if crawl.raw_summary_json:
        try:
            data = json.loads(crawl.raw_summary_json)
        except json.JSONDecodeError:
            data = {}
    return {
        "scanned": True,
        "message": "ok",
        "overall_score": data.get("overall_score"),
        "last_crawl": crawl,
        "pages_scanned": data.get("pages_scanned", crawl.pages_scanned),
        "health": data,
        "finished_at": crawl.finished_at,
    }


def inventory_rows(db: Session, env: str | None = None) -> list[dict[str, Any]]:
    env = env or seo_config()["environment"]
    pages = db.scalars(
        select(SeoPage).where(SeoPage.environment == env).order_by(SeoPage.id.desc()).limit(500)
    ).all()
    owned = _owned_internal_issues(db, env)
    by_page: dict[int, list[SeoIssue]] = {}
    for iss in owned:
        if iss.status not in ("open", "reopened") or not iss.page_id:
            continue
        by_page.setdefault(iss.page_id, []).append(iss)

    # schema types من registry إن أمكن
    reg_by_url = {p["url"]: p for p in list_registry_pages(db)}
    rows = []
    for sp in pages:
        issues = by_page.get(sp.id, [])
        reg = reg_by_url.get(sp.url) or {}
        rows.append(
            {
                "page": sp,
                "schema_types": reg.get("schema_types") or [],
                "issue_count": len(issues),
                "seo_score": page_score_from_issues(issues),
            }
        )
    return rows
