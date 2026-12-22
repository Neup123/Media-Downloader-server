"""Exercise the real authenticated Core admin route with the real candidate daemon.

Test helper only. The caller supplies its existing disposable Settings, owns
the app's worker/service manager, and closes it. ASGI transport introduces no
new listener, network access, production mode or job admission.
"""
from __future__ import annotations

import httpx

from app.main import create_app


class NativeServiceControl:
    def __init__(self, settings, name):
        self.app = create_app(settings, start_worker=True)
        self.manager = self.app.state.worker.services
        self.manager.grace = .2
        self.manager.readiness_timeout = 45
        self.name = name
        self.other = "pyload" if name == "cobalt" else "cobalt"
        self.path = f"/api/v1/engines/{name}/settings"
        self.other_path = f"/api/v1/engines/{self.other}/settings"
        self.headers = {"X-API-Key": settings.api_token}

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                 base_url="http://core.test", timeout=60, trust_env=False)

    async def verify_initial(self):
        async with self.client() as client:
            for path in (self.path, self.other_path):
                assert (await client.get(path)).status_code == 401
                assert (await client.put(path, json={"settings": {"mode": "always"}})).status_code == 401
                view = await client.get(path, headers=self.headers)
                assert view.status_code == 200
                assert view.json()["settings"] == {"mode": "off"}
                assert view.json()["state"] == "stopped"
            # Exercise the actual scheduler reconciliation and fallback lease
            # entry point while Off, not merely the settings readback.
            await self.manager.reconcile()
            for name, service in self.manager.services.items():
                try:
                    await self.manager.acquire(name, -1)
                except RuntimeError as exc:
                    assert str(exc) == f"{name} service is off"
                else:
                    raise AssertionError(f"Off service accepted a lease: {name}")
                assert -1 not in service.users and -1 not in service.logs
                assert service.process is None
            await self.manager.reconcile()
            assert all(service.process is None for service in self.manager.services.values())
            print("OFF_RECONCILE_AND_LEASE_DENIAL=PASS", flush=True)
            assert (await client.put(self.path, headers=self.headers,
                                    json={"settings": {"mode": True}})).status_code == 422

    async def save_mode(self, name, values):
        assert name == self.name
        async with self.client() as client:
            result = await client.put(self.path, headers=self.headers, json={"settings": values})
            assert result.status_code == 200
            current = await client.get(self.path, headers=self.headers)
            assert current.status_code == 200 and result.json() == current.json()
            assert current.json() == self.manager.settings_view(name)
            assert current.json()["settings"] == values
            other = await client.get(self.other_path, headers=self.headers)
            assert other.status_code == 200 and other.json()["settings"] == {"mode": "off"}
            assert other.json()["state"] == "stopped"
            assert self.manager.services[self.other].process is None
            return result.json()

    async def close(self):
        try:
            await self.manager.close()
        finally:
            self.app.state.engine.dispose()
