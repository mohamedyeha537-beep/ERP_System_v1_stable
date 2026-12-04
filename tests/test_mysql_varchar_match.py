"""لا يُعاد ALTER على عمود مطابق، حتى لا يُقفل جدول طرق الدفع."""
from infra.server_schema_patch import mysql_varchar_matches


def test_matching_varchar_is_already_applied():
    assert mysql_varchar_matches(
        "varchar(20)", "NO", "'shared'", length=20, default="shared"
    )


def test_different_length_nullability_or_default_still_needs_alter():
    assert not mysql_varchar_matches(
        "varchar(16)", "NO", "'shared'", length=20, default="shared"
    )
    assert not mysql_varchar_matches(
        "varchar(20)", "YES", "'shared'", length=20, default="shared"
    )
    assert not mysql_varchar_matches(
        "varchar(20)", "NO", "'restaurant'", length=20, default="shared"
    )
