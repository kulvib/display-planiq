"""Package the independently built production RDP view, without extraction."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
import tarfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"client/runtime"))
from clientflow_runtime import native_rdp_qualification_assets as assets


def build(root,output):
    root=root.resolve(strict=True)
    paths=sorted(p for p in root.rglob("*") if not p.is_dir())
    assets.require(0<len(paths)<=assets.MAX_FILES)
    with tarfile.open(output,mode="x",format=tarfile.USTAR_FORMAT) as tar:
        for path in paths:
            name=path.relative_to(root).as_posix()
            info=path.lstat()
            assets.require(assets.asset_name(name) and stat.S_ISREG(info.st_mode)
                           and 0<info.st_size<=assets.MAX_ARCHIVE)
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
            with os.fdopen(fd,"rb") as stream:
                item=tarfile.TarInfo(name)
                item.size=info.st_size
                item.mode=0o644
                item.mtime=0
                tar.addfile(item,stream)
    assets.require(output.stat().st_size<=assets.MAX_ARCHIVE)
    raw=output.read_bytes()
    assets.validate_archive(raw,size=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    print("NATIVE_RDP_QUALIFICATION_ARCHIVE=PASS")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    build(args.root,args.output)
