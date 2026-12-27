from __future__ import annotations

from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from infra.db import Base


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    # TEXT: بنود الصرف JSON وغيرها تتجاوز 255 حرفاً
    value: Mapped[str] = mapped_column(Text, default="")
