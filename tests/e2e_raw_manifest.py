"""Pinned CLI real synthetic HLS/DASH smoke. No external media or credentials."""
import asyncio
import functools
import http.server
from pathlib import Path
import subprocess
import tempfile
import threading
from app.adapters.raw_manifest import run_manifest

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_): pass

async def run(root, port):
    async def no(*args): return False
    for suffix in ("m3u8","mpd"):
        result=await asyncio.wait_for(run_manifest(executable="N_m3u8DL-RE",
            url=f"http://127.0.0.1:{port}/source.{suffix}",workdir=root/f"job-{suffix}",
            settings={"container":"mp4"},on_progress=no,on_log=no,is_cancelled=no), 90)
        assert len(result)==1 and result[0].suffix==".mp4"
        subprocess.run(["ffmpeg","-v","error","-protocol_whitelist","file,pipe","-i",str(result[0]),
                        "-frames:v","1","-f","null","-"],check=True,timeout=15)
        print(f"Native manifest {suffix}: merged playable output PASS",flush=True)

def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        media=root/"source"
        media.mkdir()
        common=["ffmpeg","-v","error","-f","lavfi","-i","color=c=blue:s=160x120:r=10:d=6",
                "-f","lavfi","-i","sine=frequency=440:duration=6",
                "-c:v","libx264","-g","10","-c:a","aac","-shortest"]
        subprocess.run([*common,"-f","hls","-hls_time","1","-hls_list_size","0",str(media/"source.m3u8")],check=True,timeout=30)
        subprocess.run([*common,"-f","dash","-seg_duration","1",str(media/"source.mpd")],check=True,timeout=30)
        handler=functools.partial(Quiet,directory=str(media))
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            asyncio.run(run(root,server.server_port))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

if __name__=="__main__":
    main()
