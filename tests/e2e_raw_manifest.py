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


async def exercise_worker(root, port):
    """Actual API, worker, verified manifest and local delivery on both inputs."""
    from hashlib import sha256
    import httpx
    from app.config import Settings
    from app.main import create_app
    from app.worker import JobWorker

    settings=Settings(database_url=f"sqlite:///{root/'jobs.db'}",
        api_token="fixture-manifest-api-token",data_dir=root/"data",output_dir=root/"delivered",
        max_concurrent_downloads=1,aria2_rpc_port=16991,encryption_key=None,
        allow_private_targets=True,job_timeout_seconds=90)
    app=create_app(settings,start_worker=False)
    try:
        worker=JobWorker(app.state.session_factory,settings)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                base_url="http://local-api",headers={"X-API-Key":settings.api_token}) as client:
            response=await client.put("/api/v1/engines/n-m3u8dl-re/policy",json={"enabled":True})
            assert response.status_code==200,response.text
            for suffix in ("m3u8","mpd"):
                created=await client.post("/api/v1/jobs",json={
                    "url":f"http://127.0.0.1:{port}/source.{suffix}","engine":"auto",
                    "overrides":{"container":"mp4","quality":"best"}})
                assert created.status_code==202,created.text
                item=created.json()
                assert item["engine"]=="n-m3u8dl-re"
                await asyncio.wait_for(worker._execute(item["id"]),100)
                result=(await client.get("/api/v1/jobs/"+item["id"])).json()
                assert result["status"]=="completed",result["error"]
                assert len(result["output_files"])==1
                output=result["output_files"][0]
                assert output["verified"] and output["filename"].endswith(".mp4")
                delivered=Path(output["path"])
                source=settings.data_dir/"jobs"/item["id"]/output["filename"]
                assert sha256(delivered.read_bytes()).digest()==sha256(source.read_bytes()).digest()
                subprocess.run(["ffmpeg","-v","error","-protocol_whitelist","file,pipe","-i",str(delivered),
                    "-frames:v","1","-f","null","-"],check=True,timeout=15)
                print(f"Native manifest {suffix}: Core API and verified local delivery PASS",flush=True)
    finally:
        app.state.engine.dispose()

async def exercise_exact_variant(root, port):
    async def no(*args): return False
    result=await asyncio.wait_for(run_manifest(executable="N_m3u8DL-RE",
        url=f"http://127.0.0.1:{port}/master.m3u8",workdir=root/"job-exact",
        settings={"quality":"720p","container":"mkv"},on_progress=no,on_log=no,is_cancelled=no),90)
    assert len(result)==1 and result[0].suffix==".mkv"
    height=subprocess.check_output(["ffprobe","-v","error","-protocol_whitelist","file,pipe",
        "-select_streams","v:0","-show_entries","stream=height","-of","csv=p=0",str(result[0])],
        text=True,timeout=15).strip()
    assert height=="720",height
    print("Native manifest: actual 720p variant and MKV container PASS",flush=True)

async def exercise_all(root,port):
    await run(root,port)
    await exercise_worker(root/"api",port)
    await exercise_exact_variant(root,port)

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
        # Two distinct HLS variants. Generate and verify exact selected height
        # rather than treating the CLI argv as evidence of actual quality.
        for height,width in ((480,640),(720,1280)):
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",f"color=c=blue:s={width}x{height}:r=5:d=3",
                "-c:v","libx264","-g","5","-f","hls","-hls_time","1","-hls_list_size","0",
                str(media/f"variant-{height}.m3u8")],check=True,timeout=30)
        (media/"master.m3u8").write_text(
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000,RESOLUTION=640x480\nvariant-480.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=1280x720\nvariant-720.m3u8\n")
        handler=functools.partial(Quiet,directory=str(media))
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            asyncio.run(exercise_all(root,server.server_port))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

if __name__=="__main__":
    main()
