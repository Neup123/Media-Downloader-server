"""Private, network-isolated candidate API for human-entered image responses.

Not a solver. Only the Core service's authenticated loopback client can use
this boundary; never forward its key or the native pyLoad global task API.
"""
from __future__ import annotations

import time

from flask import g, jsonify, request
from pyload.core.api import Role
from pyload.core.datatypes.exceptions import PackageDoesNotExists
from pyload.webui.app.helpers import apikey_auth, rate_limit
from pyload_captcha_owner_hook import valid_identity

MAX_BODY = 4096
PREFIX = "/core-candidate/manual"


def register_manual_api(core, bindings):
    """Register before the isolated upstream listener starts."""
    if (core.webserver.host != "127.0.0.1"
            or core.config.get("webui", "trusted_proxies") != 0):
        raise RuntimeError("Private pyLoad candidate listener required")
    app = core.webserver.app

    def reply(payload, status=200):
        response = jsonify(payload)
        response.status_code = status
        response.headers["Cache-Control"] = "no-store"
        return response

    def validate(extra=(), *, dest=1):
        # Upstream apikey_auth authenticates the key and canonical DB role.
        # A browser session is deliberately insufficient even for an admin.
        if (request.remote_addr != "127.0.0.1"
                or not request.headers.get("X-API-Key")
                or getattr(g, "user_info", {}).get("role") != Role.ADMIN):
            return None, reply({"error": "Private service authorization required"}, 403)
        if (request.mimetype != "application/json" or request.content_length is None
                or not 1 <= request.content_length <= MAX_BODY):
            return None, reply({"error": "Invalid request"}, 400)
        body = request.get_json(silent=True)
        if (not isinstance(body, dict)
                or set(body) != {"package_id", "file_id", "label", *extra}
                or not valid_identity(body.get("package_id"), body.get("file_id"), body.get("label"))):
            return None, reply({"error": "Invalid request"}, 400)
        try:
            package = core.api.get_package_data(body["package_id"])
        except PackageDoesNotExists:
            return None, reply({"error": "Owned package not found in the required stage"}, 404)
        # Revalidate the current package (not merely the captured task label).
        if (package.pid != body["package_id"] or package.name != body["label"]
                or package.folder != body["label"] or int(package.dest) != dest
                or len(package.links) != 1 or package.links[0].fid != body["file_id"]
                or package.links[0].package_id != body["package_id"]):
            return None, reply({"error": "Owned package not found in the required stage"}, 404)
        return body, None

    @app.post(PREFIX + "/attach")
    @apikey_auth
    @rate_limit(count=30, period=60)
    def candidate_attach():
        body, error = validate(dest=0)
        if error is not None:
            return error
        # The upstream presence marker is global and expires by its native
        # timeout. Only a verified collector's trusted client can attach.
        # This exposes no task or response, and never starts a download.
        core.last_client_connected = time.monotonic()
        return reply({"attached": True})

    @app.post(PREFIX + "/image")
    @apikey_auth
    @rate_limit(count=60, period=60)
    def candidate_image():
        body, error = validate()
        if error is not None:
            return error
        # The existing upstream manager only keeps manual tasks when a local
        # client is connected. Refresh only after verified package readback.
        core.last_client_connected = time.monotonic()
        return reply({"task": bindings.manual_image(**body)})

    @app.post(PREFIX + "/task")
    @apikey_auth
    @rate_limit(count=60, period=60)
    def candidate_task():
        body, error = validate()
        if error is not None:
            return error
        core.last_client_connected = time.monotonic()
        return reply({"task": bindings.manual_task(**body)})

    @app.post(PREFIX + "/answer")
    @apikey_auth
    @rate_limit(count=30, period=60)
    def candidate_answer():
        body, error = validate(("task_id", "answer"))
        if error is not None:
            return error
        # Acceptance here means a local pending human response was recorded,
        # not that a remote provider accepted it or that a download succeeded.
        return reply({"accepted": bindings.submit_manual_text(**body)})
