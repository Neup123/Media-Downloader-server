"""Actual pinned CLI transport regression on disposable loopback media."""
import asyncio
import functools
import http.server
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading

from app.adapters.raw_manifest import run_manifest


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


async def download(url, work):
    async def no(*args):
        return False
    return await asyncio.wait_for(run_manifest(
        executable="N_m3u8DL-RE", url=url, workdir=work,
        settings={"container":"mp4"}, on_progress=no, on_log=no,
        is_cancelled=no), 60)


def expect_rejected(url, work):
    try:
        asyncio.run(download(url, work))
    except (RuntimeError, ValueError):
        print("Rejected unsafe native transport fixture", flush=True)
    else:
        raise AssertionError("Native CLI accepted an unsafe transport resource")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        media=root/"source"
        media.mkdir()
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",
                        "color=c=red:s=160x120:r=10:d=3",
                        "-c:v","libx264","-g","10","-f","hls","-hls_time","1",
                        "-hls_list_size","0",str(media/"source.m3u8")],check=True,timeout=30)
        original=(media/"source.m3u8").read_text()
        # The local file is valid media, so accepting file: would actually
        # produce an output instead of merely failing on invalid fixture data.
        malicious="\n".join((media/line).as_uri() if line.endswith(".ts") else line
                             for line in original.splitlines())+"\n"
        (media/"local.m3u8").write_text(malicious)
        # Generate a deliberately untrusted certificate with a valid SAN.
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
                        "-days","1","-subj","/CN=localhost",
                        "-addext","subjectAltName=IP:127.0.0.1",
                        "-keyout",str(root/"key.pem"),"-out",str(root/"cert.pem")],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
        handler=functools.partial(Quiet,directory=str(media))
        plain=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
        tls=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root/"cert.pem",root/"key.pem")
        tls.socket=context.wrap_socket(tls.socket,server_side=True)
        for server in (plain,tls):
            threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            assert asyncio.run(download(f"http://127.0.0.1:{plain.server_port}/source.m3u8",root/"valid"))
            expect_rejected(f"http://127.0.0.1:{plain.server_port}/local.m3u8",root/"local")
            expect_rejected(f"https://127.0.0.1:{tls.server_port}/source.m3u8",root/"untrusted")
            print("Manifest transport: valid HTTP, local segment rejection and untrusted TLS rejection PASS",flush=True)
        finally:
            for server in (plain,tls):
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    main()
