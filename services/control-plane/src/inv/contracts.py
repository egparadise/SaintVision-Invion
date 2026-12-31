"""JSON Schema is authoritative. Generated types never replace boundary validation."""

from contextvars import ContextVar
from functools import lru_cache
import hashlib
from importlib.resources import files
import json
from jsonschema import Draft202012Validator, FormatChecker
from .errors import DomainError


@lru_cache
def catalog() -> dict:
    schema = json.loads(
        files("inv").joinpath("generated/core.schema.json").read_text("utf-8")
    )
    if "date-time" not in FormatChecker().checkers:
        raise RuntimeError(
            "Install jsonschema[format]; date-time validation is required"
        )
    Draft202012Validator.check_schema(schema)
    return schema


# Opt-in, scoped to concurrent model requests only. Never memoize an
# authorization, a time comparison, an observation, or the payload itself.
schema_checks = ContextVar("schema_checks", default=None)


def _plain(value):
    if type(value) is dict:
        return all(type(k) is str and _plain(v) for k, v in value.items())
    if type(value) is list:
        return all(_plain(v) for v in value)
    return type(value) in (str, int, bool, type(None))


def validate_contract(name: str, value: object) -> None:
    checks = schema_checks.get()
    key = None
    if checks is not None and name in {
        "WorkloadSpec", "SandboxLaunchSpec", "NodeResourceSnapshot", "ModelManifest", "NodeId"
    } and _plain(value):
        raw = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()
        key = name, hashlib.sha256(raw).digest()
        if key in checks:
            return
    schema = catalog()
    if name not in schema["$defs"]:
        raise DomainError("VAL-0001", "Unknown contract", 400)
    selected = {**schema, "$ref": f"#/$defs/{name}"}
    selected.pop("oneOf", None)
    errors = list(
        Draft202012Validator(selected, format_checker=FormatChecker()).iter_errors(
            value
        )
    )
    if errors:
        # Do not interpolate input values or validator errors, which can include secrets.
        raise DomainError("VAL-0002", f"{name}: invalid contract", 422)
    if key is not None and len(checks) < 512:
        checks.add(key)
