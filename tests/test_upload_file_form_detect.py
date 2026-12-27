"""request.form() يعيد starlette.UploadFile — isinstance(fastapi.UploadFile) يفشل."""
from __future__ import annotations

import io
from pathlib import Path

from fastapi import UploadFile as FastApiUploadFile
from starlette.datastructures import Headers, UploadFile as StarletteUploadFile

from modules.catalog.uploads import is_uploaded_file, save_purchase_invoice_image

# JPEG 1x1 صالح
_JPEG = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t"
    b"\x08\n\x0c\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a"
    b"\x1f\x1e\x1d\x1a\x1c\x1c $.\' \",#\x1c\x1c(7),01444\x1f\'9=82<.342"
    b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    b"\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b"
    b"\xff\xc4\x00\xb5\x10\x00\x02\x01\x03\x03\x02\x04\x03\x05\x05\x04\x04\x00\x00\x01}"
    b"\x01\x02\x03\x00\x04\x11\x05\x12!1A\x06\x13Qa\x07\"q\x142\x81\x91\xa1\x08#B\xb1"
    b"\xc1\x15R\xd1\xf0$3br\x82\t\n\x16\x17\x18\x19\x1a%&\'()*456789:CDEFGHIJSTUVWXYZ"
    b"cdefghijstuvwxyz\x83\x84\x85\x86\x87\x88\x89\x8a\x92\x93\x94\x95\x96\x97\x98\x99"
    b"\x9a\xa2\xa3\xa4\xa5\xa6\xa7\xa8\xa9\xaa\xb2\xb3\xb4\xb5\xb6\xb7\xb8\xb9\xba\xc2"
    b"\xc3\xc4\xc5\xc6\xc7\xc8\xc9\xca\xd2\xd3\xd4\xd5\xd6\xd7\xd8\xd9\xda\xe1\xe2\xe3"
    b"\xe4\xe5\xe6\xe7\xe8\xe9\xea\xf1\xf2\xf3\xf4\xf5\xf6\xf7\xf8\xf9\xfa"
    b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xfb\xd5\x1f\xff\xd9"
)


def _starlette_upload(name: str = "inv.jpg") -> StarletteUploadFile:
    return StarletteUploadFile(
        file=io.BytesIO(_JPEG),
        size=len(_JPEG),
        filename=name,
        headers=Headers({"content-type": "image/jpeg"}),
    )


def test_fastapi_isinstance_misses_starlette_form_upload() -> None:
    """Regression: الكود القديم كان يتجاهل المرفق بصمت."""
    upload = _starlette_upload()
    assert isinstance(upload, StarletteUploadFile)
    assert not isinstance(upload, FastApiUploadFile)


def test_is_uploaded_file_accepts_starlette_form_upload() -> None:
    upload = _starlette_upload()
    assert is_uploaded_file(upload) is True
    assert is_uploaded_file(None) is False
    assert is_uploaded_file("") is False
    assert is_uploaded_file("not-a-file") is False
    empty = StarletteUploadFile(
        file=io.BytesIO(b""),
        size=0,
        filename="",
        headers=Headers(),
    )
    assert is_uploaded_file(empty) is False


def test_save_purchase_invoice_image_from_starlette_upload(tmp_path: Path) -> None:
    upload = _starlette_upload("supplier-inv.jpg")
    assert is_uploaded_file(upload)
    rel = save_purchase_invoice_image(upload, tmp_path)
    assert rel.startswith("uploads/purchases/supplier_invoices/")
    assert (tmp_path / rel).is_file()
    assert (tmp_path / rel).read_bytes()[:3] == b"\xff\xd8\xff"
