"""Observe responses from a real configured TestClient without substituting handlers."""
import json
import re

from tools.route_coverage import registered_operations


def observe_writes(client, record_property):
    paths = sorted(
        (method, shape) for method, shape in registered_operations(client.app)
        if method in {"PUT","PATCH","POST","DELETE"}
    )
    record_property("integrated.inventory",json.dumps([method+" "+shape for method,shape in paths]))

    def observe(response):
        request = response.request
        if not response.is_success or not request.headers.get("authorization", "").startswith("Bearer "):
            return
        matches = [shape for method,shape in paths if method == request.method
                   and re.fullmatch(re.escape(shape).replace(r"\{\}", "[^/]+"), request.url.path)]
        if len(matches) == 1:
            operation = request.method+" "+matches[0]
            record_property("integrated.write",json.dumps([response.status_code,operation]))
    client.event_hooks["response"].append(observe)
