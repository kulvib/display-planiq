"""Actual Chrome/Hls.js decoding of generated TS and fMP4 CI-only fixtures."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"client/runtime"))
from clientflow_runtime import livestream_browser_worker as worker
from clientflow_runtime import livestream_browser_protocol as wire


def prove(ext, *, uniform=None, wrong_marker=False):
    chrome=next((shutil.which(name) for name in ("google-chrome","chromium","chromium-browser")
        if shutil.which(name)),None)
    if not chrome:
        raise RuntimeError("Chrome required")
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        nonce="a"*64
        marker=wire.marker_for_nonce(nonce)
        if wrong_marker:
            marker="".join("0" if bit=="1" else "1" for bit in marker)
        if uniform:
            source=["-f","lavfi","-i",f"color=c={uniform}:s=480x200:r=10"]
        else:
            row=b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20 for bit in marker)
            image=root/"marker.ppm"
            image.write_bytes(b"P6\n480 200\n255\n"+row*200)
            source=["-loop","1","-framerate","10","-i",str(image)]
        command=["ffmpeg","-hide_banner","-loglevel","error",*source,
            "-t","5","-an","-c:v","libx264","-pix_fmt","yuv420p",
            "-g","10","-keyint_min","10","-sc_threshold","0","-bf","0","-f","hls","-hls_time","1",
            "-hls_list_size","0","-start_number","0","-hls_segment_filename",str(root/("segment-%09d."+ext))]
        if ext=="m4s":
            command.extend(["-hls_segment_type","fmp4","-hls_fmp4_init_filename","init.mp4"])
        command.append(str(root/"index.m3u8"))
        subprocess.run(command,check=True,timeout=45)
        names=sorted(root.glob("segment-*"))[:4]
        assert len(names)==4
        playlist=["#EXTM3U","#EXT-X-VERSION:7","#EXT-X-TARGETDURATION:1","#EXT-X-MEDIA-SEQUENCE:0"]
        assets={}
        if ext=="m4s":
            playlist.append('#EXT-X-MAP:URI="init.mp4"')
            assets["init.mp4"]=(root/"init.mp4").read_bytes()
        for name in names:
            playlist.extend(("#EXTINF:1.0,",name.name))
            assets[name.name]=name.read_bytes()
        playlist.append("#EXT-X-ENDLIST")
        assets["index.m3u8"]=("\n".join(playlist)+"\n").encode()
        assets["hls.js"]=(ROOT/"frontend/node_modules/hls.js/dist/hls.min.js").read_bytes()
        source=ROOT/"frontend/src/pages/clientdetailspage"
        assets["frame.mjs"]=(source/"livestreamFrameObservation.mjs").read_bytes()
        assets["proof.mjs"]=(source/"livestreamBrowserQualification.mjs").read_bytes()
        ordered=["hls.js","frame.mjs","proof.mjs","index.m3u8"]
        if ext=="m4s":
            ordered.append("init.mp4")
        ordered.extend(name.name for name in names)
        header={"job_id":str(uuid.uuid4()),"nonce":nonce,"generation_id":str(uuid.uuid4()),
            "width":480,"height":200,"assets":[{"name":name,"size":len(assets[name]),
                "sha256":hashlib.sha256(assets[name]).hexdigest()} for name in ordered]}
        # GitHub's synthetic runner may not have the Chrome user-namespace
        # sandbox. This injection exists only here, never in the worker's RPC
        # contract or installed service.
        def spawn(command,**kwargs):
            return subprocess.Popen([command[0],"--no-sandbox",*command[1:]],**kwargs)
        # Hosted CI Chrome is not a trusted installed client executable. Only
        # the offline fixture harness can inject its own executable resolver.
        # The positive fixture for each format establishes actual Chromium/HLS
        # operation. Reject uniform fixtures without a synthetic success path.
        if uniform or wrong_marker:
            phases=[]
            previous=worker.diagnostic
            worker.diagnostic=lambda phase: phases.append(phase)
            try:
                try:
                    worker.run_browser(header,assets,binary=Path(chrome),spawn=spawn,check_resources=False,
                                       validate_binary=lambda path:path.resolve(strict=True))
                except RuntimeError as exc:
                    assert str(exc)=="Actual Chromium playback not observed"
                    assert phases==["playback_deadline"], phases
                else:
                    raise AssertionError("Nonmatching media incorrectly passed")
            finally:
                worker.diagnostic=previous
            print("ACTUAL_BROWSER_"+("WRONG_MARKER" if wrong_marker else "UNIFORM")+"_"+ext.upper()+"_REJECTED=PASS")
            return
        proof=worker.run_browser(header,assets,binary=Path(chrome),spawn=spawn,check_resources=False,
                                 validate_binary=lambda path:path.resolve(strict=True))
        assert proof["metrics"]["marker_frames"]==proof["metrics"]["nonuniform_frames"]>=3
        assert proof["asset_sha256"]==wire.asset_fingerprint(header)
        assert proof["metrics"]["width"]==480 and proof["metrics"]["height"]==200
        print("ACTUAL_BROWSER_HLS_"+ext.upper()+"=PASS",json.dumps(proof["metrics"]))


if __name__=="__main__":
    prove("ts")
    prove("m4s")
    prove("ts",uniform="black")
    prove("m4s",uniform="red")
    prove("ts",wrong_marker=True)
    prove("m4s",wrong_marker=True)
