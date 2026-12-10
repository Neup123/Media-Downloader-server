"""Actual pinned CLI transport regression on disposable loopback media."""
import asyncio
import functools
import http.server
import shutil
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading

from app.adapters.raw_manifest import run_manifest
from app.cookies import CookieAuthenticationRejected, encrypt_cookie
from app.engine_failures import EngineFailure, EngineFailureKind
from cryptography.fernet import Fernet


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


class CookieFixture(Quiet):
    def do_GET(self):
        value = self.headers.get("Cookie", "")
        if self.path == "/redirect.m3u8":
            self.send_response(302)
            self.send_header("Location", self.server.redirect_target)
            self.end_headers()
            return
        if self.path == "/capture.m3u8":
            self.server.captured.append(value)
            self.send_error(401)
            return
        if self.path.startswith("/private/") and "auth=correct" not in value:
            self.send_error(401)
            return
        super().do_GET()


async def download(url, work, cookie_dir=None, encryption_key=None):
    async def no(*args):
        return False
    return await asyncio.wait_for(run_manifest(
        executable="N_m3u8DL-RE", url=url, workdir=work,
        settings={"container":"mp4"}, on_progress=no, on_log=no,
        is_cancelled=no, cookie_dir=cookie_dir,
        cookies_file="cookies.txt" if cookie_dir else None, encryption_key=encryption_key), 60)


def expect_rejected(url, work, cookie_dir=None):
    try:
        asyncio.run(download(url, work, cookie_dir))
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
        private = media / "private"
        private.mkdir()
        for path in media.iterdir():
            if path.is_file() and (path.name == "source.m3u8" or path.suffix == ".ts"):
                shutil.copy(path, private / path.name)
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",
                        "color=c=red:s=160x120:r=10:d=3",
                        "-c:v","libx264","-g","10","-f","dash","-seg_duration","1",
                        str(private/"source.mpd")],check=True,timeout=30)
        cookie_dir = root / "cookies"
        cookie_dir.mkdir()
        (cookie_dir / "cookies.txt").write_text(
            "# Netscape HTTP Cookie File\n"
            "127.0.0.1\tFALSE\t/private/\tFALSE\t0\tauth\tcorrect\n"
            "127.0.0.1\tFALSE\t/\tFALSE\t0\tcross\tsecret\n"
        )
        invalid_dir = root / "invalid-cookies"
        invalid_dir.mkdir()
        key = Fernet.generate_key().decode()
        (invalid_dir / "cookies.txt").write_bytes(encrypt_cookie(
            b"# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/private/\tFALSE\t0\tauth\twrong\n", key))
        valid_encrypted = root / "encrypted-cookies"
        valid_encrypted.mkdir()
        (valid_encrypted / "cookies.txt").write_bytes(encrypt_cookie(
            b"# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t0\tcross\tsecret\n", key))
        # Generate a deliberately untrusted certificate with a valid SAN.
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
                        "-days","1","-subj","/CN=localhost",
                        "-addext","subjectAltName=IP:127.0.0.1",
                        "-keyout",str(root/"key.pem"),"-out",str(root/"cert.pem")],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
        handler=functools.partial(CookieFixture,directory=str(media))
        plain=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
        tls=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
        capture=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
        capture.captured=[]
        plain.redirect_target=f"http://127.0.0.1:{capture.server_port}/capture.m3u8"
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root/"cert.pem",root/"key.pem")
        tls.socket=context.wrap_socket(tls.socket,server_side=True)
        for server in (plain,tls,capture):
            threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            assert asyncio.run(download(f"http://127.0.0.1:{plain.server_port}/source.m3u8",root/"valid"))
            expect_rejected(f"http://127.0.0.1:{plain.server_port}/local.m3u8",root/"local")
            expect_rejected(f"https://127.0.0.1:{tls.server_port}/source.m3u8",root/"untrusted")
            protected=f"http://127.0.0.1:{plain.server_port}/private/source.m3u8"
            try:
                asyncio.run(download(protected, root/"missing-cookie"))
            except EngineFailure as exc:
                assert exc.kind == EngineFailureKind.AUTH_REQUIRED, exc.kind
            else:
                raise AssertionError("A protected stream worked without credentials")
            try:
                asyncio.run(download(protected, root/"invalid-cookie", invalid_dir, key))
            except CookieAuthenticationRejected:
                pass
            else:
                raise AssertionError("A rejected personal cookie was not identified")
            assert asyncio.run(download(protected, root/"protected", cookie_dir))
            assert asyncio.run(download(f"http://127.0.0.1:{plain.server_port}/private/source.mpd", root/"protected-dash", cookie_dir))
            try:
                asyncio.run(download(f"http://127.0.0.1:{plain.server_port}/redirect.m3u8", root/"redirect", valid_encrypted, key))
            except CookieAuthenticationRejected:
                raise AssertionError("Cross-origin 401 falsely invalidated the selected cookie")
            except EngineFailure:
                pass
            else:
                raise AssertionError("Cross-origin unauthorized response was accepted")
            try:
                asyncio.run(download(f"http://127.0.0.1:{plain.server_port}/redirect.m3u8", root/"redirect-no-cookie"))
            except EngineFailure as exc:
                assert exc.kind != EngineFailureKind.AUTH_REQUIRED, "Cross-origin 401 was attributed to the source"
            else:
                raise AssertionError("Cross-origin unauthorized response was accepted")
            assert capture.captured and all(not value for value in capture.captured)
            assert not list(root.glob(".downloader-cookie-*"))
            print("Manifest cookies: protected HLS/DASH, authentication and cross-origin redirect isolation PASS",flush=True)
            print("Manifest transport: valid HTTP, local segment rejection and untrusted TLS rejection PASS",flush=True)
        finally:
            for server in (plain,tls,capture):
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    main()
