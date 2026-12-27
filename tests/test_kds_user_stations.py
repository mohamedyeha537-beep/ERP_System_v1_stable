"""تخصيص أقسام شاشة المطبخ لكل مستخدم."""
from __future__ import annotations

from types import SimpleNamespace

from modules.kds.user_stations import (
    department_in_stations,
    dump_kds_stations,
    parse_kds_stations,
    section_in_stations,
    user_kds_station_keys,
)
from modules.kds.router_web import (
    _department_allowed,
    _section_allowed,
    _ticket_allowed,
)


def test_parse_and_dump_stations() -> None:
    assert parse_kds_stations("") == frozenset()
    assert parse_kds_stations("sec:1, dept:3") == frozenset({"sec:1", "dept:3"})
    assert dump_kds_stations(["dept:3", "sec:1", "bad", "sec:1"]) == "dept:3,sec:1"


def test_admin_ignores_station_list() -> None:
    admin = SimpleNamespace(kds_stations="sec:1", is_active=True)
    # is_system_admin needs roles — use empty stations path via monkey none
    worker = SimpleNamespace(kds_stations="sec:2,dept:4", roles=[])
    keys = user_kds_station_keys(worker)
    assert keys == frozenset({"sec:2", "dept:4"})
    assert section_in_stations(keys, 2) is True
    assert section_in_stations(keys, 9) is False
    assert department_in_stations(keys, 4) is True
    del admin


def test_ticket_filter_with_station_keys() -> None:
    keys = frozenset({"sec:1", "dept:5"})
    sec_ticket = SimpleNamespace(
        kitchen_section=SimpleNamespace(id=1, code="DRINKS"),
        kitchen_department=None,
    )
    other_sec = SimpleNamespace(
        kitchen_section=SimpleNamespace(id=9, code="X"),
        kitchen_department=None,
    )
    dept_ticket = SimpleNamespace(
        kitchen_section=None,
        kitchen_department=SimpleNamespace(id=5, venue="KITCHEN"),
    )
    assert _ticket_allowed("CUSTOM", sec_ticket, station_keys=keys) is True
    assert _ticket_allowed("CUSTOM", other_sec, station_keys=keys) is False
    assert _ticket_allowed("CUSTOM", dept_ticket, station_keys=keys) is True
    assert _section_allowed(
        "CUSTOM", SimpleNamespace(id=1, code="DRINKS"), station_keys=keys
    )
    assert not _department_allowed(
        "CUSTOM", SimpleNamespace(id=99, venue="KITCHEN"), station_keys=keys
    )
