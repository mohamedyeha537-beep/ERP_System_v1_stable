"""مصدر واحد لحصر الصفحات العامة (Inventory / Scanner / Sitemap).

قواعد العضوية في الـsitemaps تُحافظ حرفياً على سلوك web_marketing السابق —
الـRegistry يوحّد المصدر ولا يوسّع membership تلقائياً.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from modules.seo.config import seo_config
from modules.settings.service import get_public_base_url
from modules.web_marketing.service import (
    SURFACE_HOTEL_PORTAL,
    SURFACE_RESTAURANT_SHOP,
    get_surface_admin_config,
)

# مسارات/بادئات ممنوعة من الـregistry (تشغيل داخلي)
_PRIVATE_PREFIXES = (
    "/admin",
    "/pos",
    "/api",
    "/auth",
    "/kitchen",
    "/kds",
    "/laundry",
    "/catalog",
    "/inventory",
    "/purchases",
    "/payments",
    "/customers",
    "/reports",
    "/gl",
    "/hr",
    "/messaging",
    "/backup",
    "/print",
    "/uploads",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/static",
)


def abs_url(base: str, path: str) -> str:
    p = (path or "/").strip() or "/"
    if not p.startswith("/"):
        p = "/" + p
    if base.startswith("http"):
        return f"{base.rstrip('/')}{p}"
    return p


def resolve_public_base(db: Session) -> str:
    cfg = seo_config()
    seo_base = (cfg.get("public_base_url") or "").strip()
    if seo_base.startswith("http"):
        return seo_base.rstrip("/")
    return (get_public_base_url(db) or "").rstrip("/")


def shop_indexable(db: Session) -> bool:
    shop = get_surface_admin_config(db, SURFACE_RESTAURANT_SHOP)
    return not (shop.get("robots") or "").startswith("noindex")


def hotel_indexable(db: Session) -> bool:
    hotel = get_surface_admin_config(db, SURFACE_HOTEL_PORTAL)
    return not (hotel.get("robots") or "").startswith("noindex")


def _is_private_path(path: str) -> bool:
    p = (path or "/").split("?", 1)[0]
    if not p.startswith("/"):
        p = "/" + p
    if p == "/pos" or p.startswith("/pos/"):
        return True
    for prefix in _PRIVATE_PREFIXES:
        if p == prefix or p.startswith(prefix + "/"):
            return True
    return False


def _page(
    *,
    env: str,
    page_type: str,
    entity_type: str | None,
    entity_id: int | None,
    url: str,
    title: str | None = None,
    description: str | None = None,
    h1: str | None = None,
    canonical: str | None = None,
    indexable: bool = True,
    schema_types: list[str] | None = None,
    sitemap_bucket: str | None = None,
    last_modified_at: datetime | None = None,
    language: str = "ar",
) -> dict[str, Any]:
    return {
        "id": f"{page_type}:{entity_type or 'static'}:{entity_id or 0}:{url}",
        "environment": env,
        "url": url,
        "page_type": page_type,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "title": title,
        "description": description,
        "meta_description": description,  # توافق public_pages / API
        "h1": h1,
        "canonical": canonical or url,
        "canonical_url": canonical or url,
        "indexable": bool(indexable),
        "schema_types": list(schema_types or []),
        "sitemap_bucket": sitemap_bucket,
        "last_modified_at": (last_modified_at or datetime.now(timezone.utc)).isoformat(),
        "language": language,
    }


def _dedupe_by_url(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for p in pages:
        url = (p.get("url") or "").strip()
        if not url or url in seen:
            continue
        path = urlparse(url).path or "/"
        if _is_private_path(path):
            continue
        seen.add(url)
        out.append(p)
    return out


def list_registry_pages(db: Session) -> list[dict[str, Any]]:
    """كل الصفحات العامة القابلة للمراقبة (Inventory + Scanner)."""
    cfg = seo_config()
    env = cfg["environment"]
    base = resolve_public_base(db)
    shop = get_surface_admin_config(db, SURFACE_RESTAURANT_SHOP)
    hotel = get_surface_admin_config(db, SURFACE_HOTEL_PORTAL)
    out: list[dict[str, Any]] = []

    if shop_indexable(db):
        out.append(
            _page(
                env=env,
                page_type="restaurant_home",
                entity_type="surface",
                entity_id=None,
                url=abs_url(base, "/shop"),
                title=shop.get("meta_title") or "المطعم",
                description=shop.get("meta_description"),
                h1=shop.get("meta_title"),
                indexable=True,
                schema_types=["Organization", "Restaurant", "WebSite", "WebPage"],
                sitemap_bucket="main",
            )
        )
        out.append(
            _page(
                env=env,
                page_type="offers",
                entity_type="surface",
                entity_id=None,
                url=abs_url(base, "/offers"),
                title="العروض",
                h1="العروض",
                indexable=True,
                schema_types=["WebPage"],
                sitemap_bucket="main",
            )
        )
        out.append(
            _page(
                env=env,
                page_type="about",
                entity_type="surface",
                entity_id=None,
                url=abs_url(base, "/about"),
                title="من نحن",
                h1="من نحن",
                indexable=True,
                schema_types=["WebPage"],
                sitemap_bucket="main",
            )
        )
        try:
            from modules.catalog.models import Product, ProductCategory

            cats = db.scalars(
                select(ProductCategory).where(ProductCategory.show_in_shop.is_(True))
            ).all()
            for c in cats:
                indexable = not (
                    hasattr(c, "seo_indexable") and c.seo_indexable is False
                )
                out.append(
                    _page(
                        env=env,
                        page_type="category",
                        entity_type="product_category",
                        entity_id=c.id,
                        url=abs_url(base, f"/shop?category={c.id}"),
                        title=getattr(c, "seo_title", None) or c.name_ar,
                        description=getattr(c, "seo_description", None),
                        h1=getattr(c, "seo_h1", None) or c.name_ar,
                        indexable=indexable,
                        schema_types=["WebPage"],
                        sitemap_bucket=None,  # ليست في main/products sitemap الحالي
                    )
                )
            products = db.scalars(
                select(Product).where(
                    Product.is_active.is_(True),
                    Product.show_in_shop.is_(True),
                    Product.pos_only.is_(False),
                )
            ).all()
            for p in products:
                indexable = not (
                    hasattr(p, "seo_indexable") and p.seo_indexable is False
                )
                out.append(
                    _page(
                        env=env,
                        page_type="product",
                        entity_type="product",
                        entity_id=p.id,
                        url=abs_url(base, f"/shop?product={p.id}"),
                        title=getattr(p, "seo_title", None) or p.name_ar,
                        description=getattr(p, "seo_description", None),
                        h1=getattr(p, "seo_h1", None) or p.name_ar,
                        indexable=indexable,
                        schema_types=["Product", "WebPage"],
                        sitemap_bucket="products" if indexable else None,
                    )
                )
        except Exception:  # noqa: BLE001
            pass

    if hotel_indexable(db):
        out.append(
            _page(
                env=env,
                page_type="hotel_home",
                entity_type="surface",
                entity_id=None,
                url=abs_url(base, "/suites"),
                title=hotel.get("meta_title") or "الفندق",
                description=hotel.get("meta_description"),
                h1=hotel.get("meta_title"),
                indexable=True,
                schema_types=["Organization", "Hotel", "WebSite", "WebPage"],
                sitemap_bucket="main",
            )
        )
        # /stay في الـmain sitemap الحالي — نبقيه
        out.append(
            _page(
                env=env,
                page_type="stay_home",
                entity_type="surface",
                entity_id=None,
                url=abs_url(base, "/stay"),
                title="حجز إقامة",
                h1="حجز إقامة",
                indexable=True,
                schema_types=["WebPage"],
                sitemap_bucket="main",
            )
        )
        try:
            from modules.hotel.store_service import (
                guest_room_description,
                list_store_rooms,
                store_enabled,
            )

            if store_enabled(db):
                for card in list_store_rooms(db):
                    room = getattr(card, "room", None)
                    if room is None:
                        continue
                    indexable = not (
                        hasattr(room, "seo_indexable") and room.seo_indexable is False
                    )
                    title = getattr(room, "seo_title", None) or room.name_ar or room.number
                    out.append(
                        _page(
                            env=env,
                            page_type="hotel_room",
                            entity_type="hotel_room",
                            entity_id=room.id,
                            url=abs_url(base, f"/suites/room/{int(room.id)}"),
                            title=title,
                            description=getattr(room, "seo_description", None)
                            or guest_room_description(room)
                            or None,
                            h1=getattr(room, "seo_h1", None) or title,
                            indexable=indexable,
                            schema_types=["Hotel", "WebPage"],
                            sitemap_bucket="rooms" if indexable else None,
                            last_modified_at=getattr(room, "updated_at", None),
                        )
                    )
        except Exception:  # noqa: BLE001
            pass

    return _dedupe_by_url(out)


def main_sitemap_url_pairs(db: Session) -> list[tuple[str, str]]:
    """عضوية الـmain sitemap — نفس قواعد seo_public._sitemap_urls السابقة."""
    base = resolve_public_base(db)
    today = date.today().isoformat()
    urls: list[tuple[str, str]] = []
    if shop_indexable(db):
        for path in ("/shop", "/offers", "/about"):
            urls.append((abs_url(base, path), today))
    if hotel_indexable(db):
        for path in ("/suites", "/stay"):
            urls.append((abs_url(base, path), today))
        urls.extend(room_sitemap_url_pairs(db, base=base, today=today))
    seen: set[str] = set()
    deduped: list[tuple[str, str]] = []
    for loc, lastmod in urls:
        if not loc.startswith("http") or loc in seen:
            continue
        seen.add(loc)
        deduped.append((loc, lastmod))
    return deduped


def product_sitemap_url_pairs(
    db: Session, *, base: str | None = None, today: str | None = None
) -> list[tuple[str, str]]:
    """عضوية sitemap-products — نفس قواعد _product_urls السابقة."""
    base = base if base is not None else resolve_public_base(db)
    today = today or date.today().isoformat()
    urls: list[tuple[str, str]] = []
    if not shop_indexable(db):
        return urls
    try:
        from modules.catalog.models import Product

        products = db.scalars(
            select(Product).where(
                Product.is_active.is_(True),
                Product.show_in_shop.is_(True),
                Product.pos_only.is_(False),
            )
        ).all()
        for p in products:
            if hasattr(p, "seo_indexable") and p.seo_indexable is False:
                continue
            urls.append((abs_url(base, f"/shop?product={p.id}"), today))
    except Exception:  # noqa: BLE001
        pass
    return urls


def room_sitemap_url_pairs(
    db: Session, *, base: str | None = None, today: str | None = None
) -> list[tuple[str, str]]:
    """عضوية sitemap-rooms / جزء الغرف في main — نفس قواعد _room_urls السابقة."""
    base = base if base is not None else resolve_public_base(db)
    today = today or date.today().isoformat()
    urls: list[tuple[str, str]] = []
    try:
        from modules.hotel.store_service import list_store_rooms, store_enabled

        if store_enabled(db):
            for card in list_store_rooms(db):
                room = getattr(card, "room", None)
                rid = getattr(room, "id", None) if room is not None else None
                if rid is None:
                    continue
                if hasattr(room, "seo_indexable") and room.seo_indexable is False:
                    continue
                urls.append((abs_url(base, f"/suites/room/{int(rid)}"), today))
    except Exception:  # noqa: BLE001
        pass
    return urls


def sitemap_url_set(db: Session, bucket: str) -> set[str]:
    if bucket == "main":
        return {u for u, _ in main_sitemap_url_pairs(db)}
    if bucket == "products":
        return {u for u, _ in product_sitemap_url_pairs(db)}
    if bucket == "rooms":
        if not hotel_indexable(db):
            return set()
        return {u for u, _ in room_sitemap_url_pairs(db)}
    return set()
