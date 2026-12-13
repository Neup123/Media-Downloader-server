"""Inspect and exercise the exact installed pyLoad CAPTCHA contract offline."""
import inspect
import json
import socket
from importlib.metadata import version
from types import SimpleNamespace as NS

from pyload.core.api import Api
from pyload.core.datatypes.data import CaptchaTask as PublicTask
from pyload.core.managers.captcha_manager import CaptchaManager

assert version("pyload-ng") == "0.5.0b3.dev102"
assert {name for _, name in socket.if_nameindex()} == {"lo"}

# No actual provider, image challenge, external solver or credentials.
core = NS(_=lambda value: value, is_client_connected=lambda: True,
          addon_manager=NS(active_plugins=lambda: []))
manager = CaptchaManager(core)
core.captcha_manager = manager
api = Api(core)
first = manager.new_task("fixture", {"fixture": "first"}, "textual")
second = manager.new_task("fixture", {"fixture": "second"}, "textual")
assert manager.handle_captcha(first, 60)
assert manager.handle_captcha(second, 60)
assert api.is_captcha_waiting()
selected = api.get_captcha_task(exclusive=True)
assert selected.tid == int(first.id)
fields = set(PublicTask.model_fields)
assert fields == {"tid", "data", "type", "result_type"}, fields
# Global API has no package, file or owner argument, nor ownership
# metadata in the task response. Exclusive means a claim, not identity.
next_task = api.get_captcha_task(exclusive=True)
assert next_task.tid == int(second.id)
api.set_captcha_result(selected.tid, "synthetic-answer")
assert first.get_result() == "synthetic-answer"
assert second.get_result() is None
assert manager.get_task_by_id(selected.tid) is None
assert manager.get_task_by_id(next_task.tid) is second
print(json.dumps({
    "candidate_version": version("pyload-ng"),
    "task_fields": sorted(fields),
    "get_task_signature": str(inspect.signature(Api.get_captcha_task)),
    "submit_signature": str(inspect.signature(Api.set_captcha_result)),
    "task_owner_binding_exposed": False,
    "synthetic_global_claim_and_completion": True,
    "external_captcha_tested": False,
}, sort_keys=True))
print("ACTUAL_PYLOAD_CAPTCHA_GLOBAL_CONTRACT=PASS")
