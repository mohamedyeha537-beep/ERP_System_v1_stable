"""اختبارات Sprint 1 — Page Registry / Scanner / Health / Ownership."""
from __future__ import annotations

import os
import uuid
from html import escape

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

_DB_NAME = f"./tests/test_seo_scanner_{uuid.uuid4().hex[:8]}.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_NAME}"
os.environ.setdefault("SECRET_KEY", "test-secret-key-32-characters-long")
os.environ.setdefault("DEFAULT_ADMIN_USERNAME", "admin")
os.environ.setdefault("DEFAULT_ADMIN_PASSWORD", "admin123")
os.environ["PUBLIC_BASE_URL"] = "https://pos.baytak.ly"
os.environ["SEO_PUBLIC_BASE_URL"] = "https://pos.baytak.ly"
os.environ["SEO_AGENT_ENABLED"] = "true"
os.environ["SEO_ENVIRONMENT"] = "staging"
os.environ["SEO_AGENT_API_KEY"] = "test-seo-scanner-key"
os.environ["SESSION_HTTPS_ONLY"] = "false"

from app.main import create_app  # noqa: E402
from app.rate_limit import reset_rate_limits_for_tests  # noqa: E402
from infra.config import get_settings  # noqa: E402
from infra.db import get_session_factory, reset_engine  # noqa: E402
from modules.seo.config import clear_seo_config_cache  # noqa: E402
from modules.seo.health_score import score_from_severity_counts  # noqa: E402
from modules.seo.models import SeoCrawlRun, SeoIssue, SeoPage  # noqa: E402
from modules.seo.page_registry import (  # noqa: E402
    list_registry_pages,
    main_sitemap_url_pairs,
    product_sitemap_url_pairs,
    room_sitemap_url_pairs,
)
from modules.seo.scanner_service import (  # noqa: E402
    INTERNAL_SCANNER_AGENT,
    ConcurrentScanError,
    has_running_internal_scan,
    health_from_last_scan,
    run_internal_seo_scan,
)
from modules.web_marketing.seo_public import (  # noqa: E402
    build_sitemap_products_xml,
    build_sitemap_rooms_xml,
    build_sitemap_xml,
)
from modules.web_marketing.service import (  # noqa: E402
    SURFACE_RESTAURANT_SHOP,
    get_public_web_config,
)


def _fresh_db() -> None:
    reset_engine()
    get_settings.cache_clear()
    clear_seo_config_cache()
    for extra in ("", "-shm", "-wal"):
        path = _DB_NAME + extra
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


@pytest.fixture(autouse=True)
def _clear_rate_limits():
    reset_rate_limits_for_tests()
    yield
    reset_rate_limits_for_tests()


@pytest.fixture
def client():
    _fresh_db()
    os.environ["PUBLIC_BASE_URL"] = "https://pos.baytak.ly"
    os.environ["SEO_PUBLIC_BASE_URL"] = "https://pos.baytak.ly"
    clear_seo_config_cache()
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as c:
        yield c
    reset_engine()
    get_settings.cache_clear()
    clear_seo_config_cache()


def _db():
    return get_session_factory()()


def _good_html(
    *,
    title: str = "Shop",
    description: str = "Desc",
    h1: str = "Hello",
    canonical: str = "https://pos.baytak.ly/shop",
    robots: str = "index,follow",
    schema_ok: bool = True,
    img_alt: str = "photo",
    extra_link: str | None = None,
) -> str:
    ld = '{"@type":"WebPage","name":"x"}' if schema_ok else "{not-json"
    link = f'<a href="{escape(extra_link)}">x</a>' if extra_link else ""
    return f"""<!doctype html><html lang="ar" dir="rtl"><head>
    <title>{escape(title)}</title>
    <meta name="description" content="{escape(description)}" />
    <meta name="robots" content="{escape(robots)}" />
    <link rel="canonical" href="{escape(canonical)}" />
    <meta property="og:title" content="{escape(title)}" />
    <meta property="og:image" content="https://pos.baytak.ly/static/x.png" />
    <script type="application/ld+json">{ld}</script>
    </head><body><h1>{escape(h1)}</h1>
    <img src="/static/a.png" alt="{escape(img_alt)}" />
    {link}
    </body></html>"""


def _fetch_map(mapping: dict[str, tuple[int, str]]) -> callable:
    def _fn(url: str) -> tuple[int, str, str]:
        if url not in mapping:
            return 404, "<html><title>404</title></html>", url
        status, html = mapping[url]
        return status, html, url

    return _fn


class TestRegistry:
    def test_dedupe_and_no_private_urls(self, client: TestClient) -> None:
        with _db() as db:
            pages = list_registry_pages(db)
            urls = [p["url"] for p in pages]
            assert len(urls) == len(set(urls))
            for u in urls:
                assert "/admin" not in u
                assert "/api/" not in u and not u.rstrip("/").endswith("/api")
                assert "/pos" not in u.split("?")[0].replace("https://pos.baytak.ly", "")
                path = u.split("pos.baytak.ly", 1)[-1]
                assert not path.startswith("/pos")
                assert "/auth" not in path

    def test_sitemap_membership_preserved(self, client: TestClient) -> None:
        with _db() as db:
            main_reg = {u for u, _ in main_sitemap_url_pairs(db)}
            # build via public layer (بعد التفويض)
            xml = build_sitemap_xml(db)
            for u in main_reg:
                assert u in xml
            # منتجات ليست في main افتراضياً (ما لم تكن غرفة في main)
            prod = {u for u, _ in product_sitemap_url_pairs(db)}
            for u in prod:
                assert u.startswith("https://pos.baytak.ly/shop?product=")
                # المنتجات في products sitemap وليس شرطاً في main
            prod_xml = build_sitemap_products_xml(db)
            rooms_xml = build_sitemap_rooms_xml(db)
            assert "urlset" in prod_xml
            assert "urlset" in rooms_xml
            # /stay و /suites في main إن كان الفندق قابلاً للفهرسة
            if any("/suites" in u for u in main_reg):
                assert "https://pos.baytak.ly/stay" in main_reg
                assert "https://pos.baytak.ly/suites" in main_reg


class TestEntityResolver:
    def test_empty_entity_fields_keep_surface(self, client: TestClient) -> None:
        with _db() as db:
            base = get_public_web_config(db, SURFACE_RESTAURANT_SHOP, page_path="/shop")
            with_entity = get_public_web_config(
                db,
                SURFACE_RESTAURANT_SHOP,
                page_path="/shop",
                entity_type="product",
                entity_id=999999,
            )
            assert with_entity["page_title"] == base["page_title"]
            assert with_entity["meta_description"] == base["meta_description"]


class TestScanner:
    def test_missing_title_description_canonical_schema_noindex(self, client: TestClient) -> None:
        shop = "https://pos.baytak.ly/shop"
        offers = "https://pos.baytak.ly/offers"
        about = "https://pos.baytak.ly/about"
        mapping = {
            shop: (
                200,
                _good_html(
                    title="",
                    description="",
                    canonical="https://pos.baytak.ly/other",
                    schema_ok=False,
                    robots="noindex,nofollow",
                ),
            ),
            offers: (200, _good_html(canonical=offers, title="Offers")),
            about: (200, _good_html(canonical=about, title="About")),
        }
        # باقي الـregistry — HTML جيد افتراضي
        with _db() as db:
            for p in list_registry_pages(db):
                mapping.setdefault(
                    p["url"],
                    (200, _good_html(title=p.get("title") or "T", canonical=p["url"])),
                )
            crawl = run_internal_seo_scan(db, fetch_fn=_fetch_map(mapping))
            db.commit()
            assert crawl.status == "completed"
            assert crawl.agent_name == INTERNAL_SCANNER_AGENT
            types = {
                i.issue_type
                for i in db.scalars(select(SeoIssue).where(SeoIssue.crawl_run_id == crawl.id)).all()
            }
            assert "missing_title" in types or "missing_description" in types
            assert "canonical_mismatch" in types
            assert "invalid_schema" in types
            assert "indexability" in types

    def test_issue_dedup_and_no_touch_foreign_agent(self, client: TestClient) -> None:
        with _db() as db:
            # مشكلة من وكيل خارجي
            foreign_crawl = SeoCrawlRun(
                environment="staging",
                agent_name="n8n_technical",
                status="completed",
                pages_scanned=1,
                issues_found=1,
            )
            db.add(foreign_crawl)
            db.flush()
            page = SeoPage(
                environment="staging",
                page_type="restaurant_home",
                url="https://pos.baytak.ly/shop",
                indexable=True,
            )
            db.add(page)
            db.flush()
            foreign_issue = SeoIssue(
                environment="staging",
                crawl_run_id=foreign_crawl.id,
                page_id=page.id,
                severity="high",
                issue_type="missing_description",
                title="from n8n",
                status="open",
            )
            db.add(foreign_issue)
            db.commit()
            foreign_id = foreign_issue.id

            mapping = {}
            for p in list_registry_pages(db):
                mapping[p["url"]] = (
                    200,
                    _good_html(title=p.get("title") or "T", description="d", canonical=p["url"]),
                )
            run_internal_seo_scan(db, fetch_fn=_fetch_map(mapping))
            db.commit()
            still = db.get(SeoIssue, foreign_id)
            assert still is not None
            assert still.status == "open"
            assert still.title == "from n8n"

            # dedup: شغّل مرتين — لا تتضاعف مشاكل missing_title لنفس الصفحة
            mapping[list(mapping.keys())[0]] = (
                200,
                _good_html(title="", description="d", canonical=list(mapping.keys())[0]),
            )
            run_internal_seo_scan(db, fetch_fn=_fetch_map(mapping))
            db.commit()
            run_internal_seo_scan(db, fetch_fn=_fetch_map(mapping))
            db.commit()
            opens = db.scalars(
                select(SeoIssue).where(
                    SeoIssue.issue_type == "missing_title",
                    SeoIssue.status.in_(("open", "reopened")),
                )
            ).all()
            # صفحة واحدة → مشكلة واحدة مفتوحة من internal
            internal_opens = []
            for iss in opens:
                cr = db.get(SeoCrawlRun, iss.crawl_run_id)
                if cr and cr.agent_name == INTERNAL_SCANNER_AGENT:
                    internal_opens.append(iss)
            assert len(internal_opens) <= 1

    def test_broken_internal_link(self, client: TestClient) -> None:
        with _db() as db:
            mapping = {}
            broken = "https://pos.baytak.ly/shop?product=999001"
            for p in list_registry_pages(db):
                if p["url"].endswith("/shop"):
                    mapping[p["url"]] = (
                        200,
                        _good_html(title="Shop", canonical=p["url"], extra_link=broken),
                    )
                else:
                    mapping[p["url"]] = (
                        200,
                        _good_html(title=p.get("title") or "T", canonical=p["url"]),
                    )
            mapping[broken] = (404, "<html><title>404</title></html>")
            crawl = run_internal_seo_scan(db, fetch_fn=_fetch_map(mapping))
            db.commit()
            types = {
                i.issue_type
                for i in db.scalars(
                    select(SeoIssue).where(SeoIssue.crawl_run_id == crawl.id)
                ).all()
            }
            assert "broken_internal_link" in types

    def test_concurrent_scan_blocked(self, client: TestClient) -> None:
        with _db() as db:
            db.add(
                SeoCrawlRun(
                    environment="staging",
                    agent_name=INTERNAL_SCANNER_AGENT,
                    status="running",
                )
            )
            db.commit()
            assert has_running_internal_scan(db) is True
            with pytest.raises(ConcurrentScanError):
                run_internal_seo_scan(db, fetch_fn=_fetch_map({}))

    def test_health_score_last_scan_only(self, client: TestClient) -> None:
        assert score_from_severity_counts({"critical": 1, "high": 0, "medium": 0, "low": 0}) == 75
        assert score_from_severity_counts({"critical": 4}) == 0
        with _db() as db:
            # عزل: احذف أي crawls سابقة إن بقيت من اتصال مفتوح
            for row in db.scalars(select(SeoCrawlRun)).all():
                db.delete(row)
            db.commit()
            h0 = health_from_last_scan(db)
            assert h0["scanned"] is False
            assert h0["overall_score"] is None
            mapping = {}
            for p in list_registry_pages(db):
                mapping[p["url"]] = (
                    200,
                    _good_html(title=p.get("title") or "T", description="d", canonical=p["url"]),
                )
            run_internal_seo_scan(db, fetch_fn=_fetch_map(mapping))
            db.commit()
            h1 = health_from_last_scan(db)
            assert h1["scanned"] is True
            assert isinstance(h1["overall_score"], int)
            assert 0 <= h1["overall_score"] <= 100

    def test_ssrf_host_rejected(self, client: TestClient) -> None:
        from modules.seo.scanner_service import _assert_registry_url

        with pytest.raises(ValueError):
            _assert_registry_url(
                "https://evil.example/x",
                public_base="https://pos.baytak.ly",
                allowed_host="pos.baytak.ly",
            )

    def test_unauthorized_scan_redirects(self, client: TestClient) -> None:
        r = client.post("/admin/seo/scan", follow_redirects=False)
        assert r.status_code in (302, 303, 401, 403)
