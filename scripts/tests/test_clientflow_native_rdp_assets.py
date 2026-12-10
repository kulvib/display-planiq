import hashlib
import io
import tarfile

import pytest

from clientflow_runtime import native_rdp_qualification_assets as assets


def package(rows):
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode="w",format=tarfile.USTAR_FORMAT) as tar:
        for name,value in rows:
            item=tarfile.TarInfo(name)
            item.size=len(value)
            tar.addfile(item,io.BytesIO(value))
    return out.getvalue()


def validate(raw):
    return assets.validate_archive(raw,size=len(raw),sha256=hashlib.sha256(raw).hexdigest())


def fixture(monkeypatch):
    rows=[(name,b"test only "+name.encode()) for name in sorted(assets.REQUIRED)]
    rows.append(("assets/qualification-test.js",b"fixture"))
    monkeypatch.setattr(assets,"PINNED",{n:(len(v),hashlib.sha256(v).hexdigest())
        for n,v in rows if n in assets.PINNED})
    return rows


def test_exact_asset_package(monkeypatch):
    rows=fixture(monkeypatch)
    assert validate(package(rows))==dict(rows)
    raw=package(rows)
    with pytest.raises(ValueError):
        assets.validate_archive(raw,size=len(raw),sha256="0"*64)


@pytest.mark.parametrize("change",["duplicate","missing","unknown","traversal","wasm","oversize"])
def test_malformed_asset_package_denied(monkeypatch,change):
    rows=fixture(monkeypatch)
    if change=="duplicate":rows.append(rows[0])
    elif change=="missing":rows.pop(0)
    elif change=="unknown":rows.append(("secret.json",b"x"))
    elif change=="traversal":rows.append(("../assets/x.js",b"x"))
    elif change=="wasm":rows=[(n,b"x" if n.endswith(".wasm") else v) for n,v in rows]
    elif change=="oversize":monkeypatch.setattr(assets,"MAX_ARCHIVE",1024)
    with pytest.raises(ValueError):
        validate(package(rows))
