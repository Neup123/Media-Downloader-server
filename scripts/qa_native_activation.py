import asyncio
import secrets
import tempfile
from pathlib import Path
from app.config import Settings
from scripts.native_service_control import NativeServiceControl

async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(database_url=f"sqlite:///{root / 'qa.db'}",
                            api_token=secrets.token_urlsafe(48),
                            data_dir=root, output_dir=root / "downloads",
                            max_concurrent_downloads=1, aria2_rpc_port=16801,
                            encryption_key=None, allow_private_targets=False,
                            cobalt_guarded_runtime=True)
        control = NativeServiceControl(settings, "cobalt")
        try:
            await control.verify_initial()
            print("QA_INITIAL_OFF_AND_AUTH_PASS", flush=True)
            result = await control.save_mode("cobalt", {"mode": "always"})
            assert result["state"] == "running", result["state"]
            service = control.manager.services["cobalt"]
            assert service.process is not None and service.process.returncode is None
            print("QA_NATIVE_COBALT_RUNNING_PASS", flush=True)
            result = await control.save_mode("cobalt", {"mode": "off"})
            assert result["state"] == "stopped", result["state"]
            assert service.process is None
            print("QA_NATIVE_COBALT_STOPPED_PASS", flush=True)
        finally:
            await control.close()
    print("QA_NATIVE_AUTHENTICATED_ACTIVATION_PASS", flush=True)

if __name__ == "__main__":
    asyncio.run(main())
