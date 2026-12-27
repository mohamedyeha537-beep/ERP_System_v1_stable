"""عمود app_settings.value يجب أن يستوعب JSON بنود الصرف الطويل."""
from __future__ import annotations

import json

from modules.settings.models import AppSetting


def test_app_setting_value_is_text_not_varchar255():
    col = AppSetting.__table__.c.value
    type_name = type(col.type).__name__.lower()
    assert "text" in type_name or getattr(col.type, "length", None) in (None, 0) or (
        getattr(col.type, "length", 0) or 0
    ) > 255


def test_pay_categories_json_exceeds_255():
    from modules.payments.pay_categories import DEFAULT_CATEGORIES

    payload = json.dumps(
        [
            {
                "key": c["key"],
                "label": c["label"],
                "active": True,
                "kind": c["kind"],
                "gl_account_id": 19,
            }
            for c in DEFAULT_CATEGORIES
        ],
        ensure_ascii=False,
    )
    assert len(payload) > 255
