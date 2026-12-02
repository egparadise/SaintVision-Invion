"""PG-free product ObjectStore/SigV4 boundaries for the S3 adapter."""

from contextlib import contextmanager
from datetime import datetime, timezone
import ast
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
from uuid import UUID
import zlib

import pytest

from inv.errors import DomainError
from inv.object_store import LocalObjectStore, ObjectDigest
from inv.s3_client import HttpResponse, S3Client, S3Config, _authorization
from inv.s3_object_store import S3Objects, make_s3_locator

ROOT = Path(__file__).resolve().parents[2]
TENANT = "aaaaaaaa-1111-4111-8111-111111111111"
OBJECT = "22222222-2222-4222-8222-222222222222"
PROJECT = "proj_01JTEST"
BODY = b"immutable object bytes"
SHA = hashlib.sha256(BODY).hexdigest()
LOCATOR = make_s3_locator("product", TENANT, PROJECT, "objects", OBJECT)


def _route_parameter_names(function):
    arguments = [
        *function.args.posonlyargs,
        *function.args.args,
        *function.args.kwonlyargs,
    ]
    names = {argument.arg.replace("_", "").lower() for argument in arguments}
    parameter_nodes = [
        *(argument.annotation for argument in arguments if argument.annotation),
        *function.args.defaults,
        *(default for default in function.args.kw_defaults if default),
    ]
    for node in parameter_nodes:
        for call in (child for child in ast.walk(node) if isinstance(child, ast.Call)):
            for keyword in call.keywords:
                if (
                    keyword.arg == "alias"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    names.add(keyword.value.value.replace("_", "").lower())
    return names


class FakeClient:
    def __init__(self):
        self.calls = []
        self.put_response = HttpResponse(200, {}, b"")
        self.get_response = HttpResponse(200, {"x-amz-meta-content-sha256": SHA}, BODY)
        self.head_response = HttpResponse(200, {}, b"")
        self.delete_response = HttpResponse(204, {}, b"")
        self.put_error = None

    def request(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers), body))
        return HttpResponse(200, {}, b"")

    def put(self, key, body, digest):
        self.calls.append(("PUT", key, body, digest))
        if self.put_error:
            raise self.put_error
        return self.put_response

    def get(self, key, version_id=None):
        self.calls.append(("GET", key) if version_id is None else ("GET", key, version_id))
        return self.get_response

    def head(self, key, version_id=None):
        self.calls.append(("HEAD", key) if version_id is None else ("HEAD", key, version_id))
        return self.head_response

    def delete(self, key, version_id=None):
        self.calls.append(("DELETE", key) if version_id is None else ("DELETE", key, version_id))
        return self.delete_response


def store(client=None):
    return S3Objects("s3-compatible-v1", "product", client or FakeClient())


def test_server_builds_only_canonical_scoped_locators():
    assert LOCATOR == (
        "product/v1/tenants/aaaaaaaa-1111-4111-8111-111111111111/"
        "projects/proj_01JTEST/objects/22222222-2222-4222-8222-222222222222"
    )
    assert UUID(LOCATOR.rsplit("/", 1)[1]) == UUID(OBJECT)
    with pytest.raises(ValueError):
        make_s3_locator("product", TENANT, "../foreign", "objects", OBJECT)
    with pytest.raises(ValueError):
        make_s3_locator("product", TENANT, PROJECT, "unbounded", OBJECT)


@pytest.mark.parametrize(
    "locator",
    [
        "../product/" + LOCATOR,
        LOCATOR.replace("/objects/", "/unknown/"),
        LOCATOR.replace(TENANT, TENANT.upper()),
        LOCATOR + "/extra",
    ],
)
def test_provider_rejects_noncanonical_or_outside_prefix_locators(locator):
    with pytest.raises(DomainError) as error:
        store().exists(locator)
    assert error.value.code == "STORE-0002"


def test_put_get_hash_and_idempotent_timeout_use_actual_bytes_not_etag():
    client = FakeClient()
    client.put_error = TimeoutError("provider detail must not escape")
    provider = store(client)

    provider.put(LOCATOR, BODY, SHA)
    assert provider.get(LOCATOR, SHA, len(BODY)) == BODY
    assert provider.hash(LOCATOR) == ObjectDigest(SHA, len(BODY))
    assert [call[0] for call in client.calls] == ["PUT", "GET", "GET", "GET"]


def test_put_access_denied_is_never_lowered_to_idempotent_success():
    client = FakeClient()
    client.put_response = HttpResponse(403, {}, b"")
    with pytest.raises(DomainError) as error:
        store(client).put(LOCATOR, BODY, SHA)
    assert error.value.code == "STORE-0001" and error.value.retryable is True
    assert [call[0] for call in client.calls] == ["PUT"]


def test_conditional_put_conflict_preserves_existing_bytes_and_is_not_success():
    client = FakeClient()
    client.put_response = HttpResponse(412, {}, b"")
    different = b"replacement must not overwrite committed bytes"
    with pytest.raises(DomainError) as error:
        store(client).put(LOCATOR, different, hashlib.sha256(different).hexdigest())
    assert error.value.code == "STORE-0005" and error.value.status == 409
    assert client.get_response.body == BODY
    assert [call[0] for call in client.calls] == ["PUT", "GET"]


@pytest.mark.parametrize(
    "outcome",
    [HttpResponse(409, {}, b""), HttpResponse(503, {}, b""), TimeoutError("ambiguous")],
    ids=["409", "503", "timeout"],
)
def test_unpublished_put_never_deletes_the_differing_existing_object(outcome):
    client = FakeClient()
    if isinstance(outcome, BaseException):
        client.put_error = outcome
    else:
        client.put_response = outcome
    different = b"bytes that lost the immutable race"
    with pytest.raises(DomainError) as error:
        store(client).put(LOCATOR, different, hashlib.sha256(different).hexdigest())
    assert error.value.code == "STORE-0005"
    assert "DELETE" not in [call[0] for call in client.calls]


def _md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


TRUNCATED = BODY[:7]


def verify_failure(provider):
    with pytest.raises(DomainError) as error:
        provider.put(LOCATOR, BODY, SHA)
    assert (error.value.code, error.value.status, error.value.retryable) == ("VERIFY-0010", 422, False)


@pytest.mark.parametrize(
    "readback",
    [
        HttpResponse(200, {"x-amz-meta-content-sha256": SHA, "ETag": f'"{_md5(TRUNCATED)}"'}, TRUNCATED),
        HttpResponse(200, {"x-amz-meta-content-sha256": "0" * 64, "ETag": f'"{_md5(BODY)}"'}, BODY),
    ],
    ids=["truncated-body", "metadata-digest"],
)
def test_published_mismatch_abstains_from_any_delete(readback):
    # No read or ETag proves which writer owns the stored generation, so the
    # put never deletes; VERIFY-0010 reports the residue instead.
    client = FakeClient()
    client.get_response = readback
    verify_failure(store(client))
    assert client.calls == [("PUT", LOCATOR, BODY, SHA), ("GET", LOCATOR)]


@pytest.mark.parametrize(
    "read", [HttpResponse(500, {}, b""), HttpResponse(404, {}, b""), OSError("read down")],
    ids=["500", "404", "raises"],
)
def test_an_unavailable_read_stays_retryable_unavailable_and_never_deletes(read):
    client = FakeClient()
    if isinstance(read, BaseException):
        def get(key):
            client.calls.append(("GET", key))
            raise read
        client.get = get
    else:
        client.get_response = read
    with pytest.raises(DomainError) as error:
        store(client).put(LOCATOR, BODY, SHA)
    assert (error.value.code, error.value.retryable) == ("STORE-0001", True)
    assert "DELETE" not in [call[0] for call in client.calls]


class ConditionalStore:
    """In-memory provider honouring If-None-Match: * with content ETags."""

    def __init__(self, truncate_first):
        self.objects = {}
        self.truncate = truncate_first
        self.deletes = []

    def etag(self, key):
        return f'"{_md5(self.objects[key].body)}"'

    def put(self, key, body, digest):
        if key in self.objects:
            return HttpResponse(412, {}, b"")
        stored = body[:7] if self.truncate else body
        self.truncate = False
        self.objects[key] = HttpResponse(200, {"x-amz-meta-content-sha256": digest}, stored)
        return HttpResponse(200, {"ETag": self.etag(key)}, b"")

    def get(self, key):
        if key not in self.objects:
            return HttpResponse(404, {}, b"")
        stored = self.objects[key]
        return HttpResponse(200, {**stored.headers, "ETag": self.etag(key)}, stored.body)

    def head(self, key):
        return HttpResponse(200 if key in self.objects else 404, {}, b"")

    def delete(self, key, *args, **kwargs):
        self.deletes.append(key)
        self.objects.pop(key, None)
        return HttpResponse(204, {}, b"")


def test_a_later_verified_writer_with_the_same_bytes_and_etag_survives():
    # Codex reproduction on 9dedae3d: this request's PUT stored truncated bytes;
    # before its cleanup another actor removed them and a later writer
    # published identical bytes, verified its own read and so owns them.  The
    # ETag matches what this request observed, so an ETag-conditioned DELETE
    # would remove the later writer's object.  Nothing may be deleted.
    client = ConditionalStore(truncate_first=True)
    provider = store(client)
    later = store(client)
    truncated_sha = hashlib.sha256(TRUNCATED).hexdigest()
    observed_etags = []
    original_get = client.get

    def get_then_replace(key):
        observed = original_get(key)
        observed_etags.append(observed.headers.get("etag"))
        client.get = original_get
        client.objects.pop(key)
        later.put(LOCATOR, TRUNCATED, truncated_sha)
        return observed

    client.get = get_then_replace
    verify_failure(provider)

    assert client.deletes == []
    assert observed_etags == [client.etag(LOCATOR)]
    assert later.get(LOCATOR, truncated_sha, len(TRUNCATED)) == TRUNCATED
    # A retry of the original body meets the later writer's immutable object:
    # an honest conflict, never a success and never a delete.
    with pytest.raises(DomainError) as error:
        provider.put(LOCATOR, BODY, SHA)
    assert error.value.code == "STORE-0005"
    assert client.deletes == []
    assert later.get(LOCATOR, truncated_sha, len(TRUNCATED)) == TRUNCATED


def test_own_corrupt_residue_stays_and_a_retry_is_an_honest_conflict():
    client = ConditionalStore(truncate_first=True)
    provider = store(client)
    verify_failure(provider)
    assert client.objects[LOCATOR].body == TRUNCATED
    with pytest.raises(DomainError) as error:
        provider.put(LOCATOR, BODY, SHA)
    assert error.value.code == "STORE-0005"
    assert client.deletes == []


def test_an_existing_object_survives_a_conflicting_put_in_the_conditional_store():
    client = ConditionalStore(truncate_first=False)
    provider = store(client)
    provider.put(LOCATOR, BODY, SHA)
    different = b"a different immutable byte string"
    with pytest.raises(DomainError) as error:
        provider.put(LOCATOR, different, hashlib.sha256(different).hexdigest())
    assert error.value.code == "STORE-0005"
    assert provider.get(LOCATOR, SHA, len(BODY)) == BODY
    assert client.deletes == []


def test_put_has_no_key_only_delete_and_the_client_no_conditional_delete():
    import inspect
    import textwrap

    from inv import s3_client, s3_object_store

    put_source = inspect.getsource(s3_object_store.S3Objects.put)
    assert ".delete(" not in put_source
    # The only delete reachable from put removes one exact S3 version.
    helper = ast.parse(
        textwrap.dedent(
            inspect.getsource(s3_object_store.S3Objects._remove_own_corrupt_generation)
        )
    )
    deletes = [
        node
        for node in ast.walk(helper)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "delete"
    ]
    assert len(deletes) == 1
    assert [keyword.arg for keyword in deletes[0].keywords] == ["version_id"]
    assert "conditional_delete" not in inspect.getsource(s3_object_store)
    assert "if_match" not in inspect.getsource(s3_client)


@pytest.mark.parametrize("damage", ["body", "metadata", "size"])
def test_get_fails_closed_on_every_integrity_drift(damage):
    client = FakeClient()
    if damage == "body":
        client.get_response = HttpResponse(200, {"x-amz-meta-content-sha256": SHA}, b"different")
    elif damage == "metadata":
        client.get_response = HttpResponse(200, {"x-amz-meta-content-sha256": "0" * 64}, BODY)
    expected_size = len(BODY) + 1 if damage == "size" else len(BODY)
    with pytest.raises(DomainError) as error:
        store(client).get(LOCATOR, SHA, expected_size)
    assert error.value.code == "VERIFY-0010"


def test_delete_requires_a_subsequent_not_found_observation():
    client = FakeClient()
    provider = store(client)
    with pytest.raises(DomainError) as error:
        provider.delete(LOCATOR)
    assert error.value.code == "STORE-0001" and error.value.retryable is True
    client.head_response = HttpResponse(404, {}, b"")
    provider.delete(LOCATOR)


class FakeFiles:
    def __init__(self):
        self.body = None

    def put(self, locator, body, digest):
        assert hashlib.sha256(body).hexdigest() == digest
        self.body = body

    def read(self, locator, digest, size):
        assert len(self.body) == size and hashlib.sha256(self.body).hexdigest() == digest
        return self.body

    def exists(self, locator):
        return self.body is not None

    def hash(self, locator):
        return ObjectDigest(hashlib.sha256(self.body).hexdigest(), len(self.body))

    def remove(self, locator):
        self.body = None


class FakeLocal:
    def __init__(self):
        self.files = FakeFiles()

    @contextmanager
    def locked(self):
        yield self.files


def test_local_objects_are_exposed_through_the_same_spi_without_scope_discard():
    provider = LocalObjectStore(FakeLocal())
    locator = "obj-" + UUID(OBJECT).hex
    provider.put(locator, BODY, SHA)
    assert provider.exists(locator) is True
    assert provider.get(locator, SHA, len(BODY)) == BODY
    assert provider.hash(locator) == ObjectDigest(SHA, len(BODY))
    different = b"replacement"
    with pytest.raises(DomainError) as error:
        provider.put(locator, different, hashlib.sha256(different).hexdigest())
    assert error.value.code == "STORE-0005" and error.value.status == 409
    assert provider.get(locator, SHA, len(BODY)) == BODY
    provider.delete(locator)
    assert provider.exists(locator) is False
    assert provider.provider_id == "local-bounded-v1"


def test_the_preflight_imports_the_product_signer_instead_of_copying_it():
    spec = importlib.util.spec_from_file_location(
        "verify_storage_roundtrip_shared", ROOT / "tools" / "verify_storage_roundtrip.py"
    )
    verifier = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(verifier)
    assert verifier.S3Client is S3Client
    assert not hasattr(verifier, "_sign")


def test_public_request_contracts_never_accept_object_id_or_provider_locator():
    schema = json.loads(
        (ROOT / "contracts" / "v1alpha1" / "core.schema.json").read_text(encoding="utf-8")
    )
    request_names = {
        name for name in schema["$defs"] if name.endswith(("Input", "Request", "Spec", "Command"))
    }

    def property_names(value, definitions, seen=frozenset()):
        if not isinstance(value, dict):
            return set()
        reference = value.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            name = reference.rsplit("/", 1)[1]
            if name in seen:
                return set()
            return property_names(definitions[name], definitions, seen | {name})
        found = set(value.get("properties", {}))
        for child in value.values():
            if isinstance(child, dict):
                found |= property_names(child, definitions, seen)
            elif isinstance(child, list):
                for item in child:
                    found |= property_names(item, definitions, seen)
        return found

    forbidden = {"objectId", "locator"}
    violations = {
        name: sorted(forbidden & property_names(schema["$defs"][name], schema["$defs"], {name}))
        for name in request_names
        if forbidden & property_names(schema["$defs"][name], schema["$defs"], {name})
    }
    standalone_requests = sorted((ROOT / "contracts").glob("*-request.schema.json"))
    for path in standalone_requests:
        standalone = json.loads(path.read_text(encoding="utf-8"))
        leaked = sorted(forbidden & property_names(standalone, standalone.get("$defs", {})))
        if leaked:
            violations[path.name] = leaked
    app = ast.parse(
        (ROOT / "services/control-plane/src/inv/app.py").read_text(encoding="utf-8-sig")
    )
    verbs = {"get", "post", "put", "patch", "delete", "websocket"}
    for function in (
        node for node in ast.walk(app) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ):
        routes = [
            decorator
            for decorator in function.decorator_list
            if isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr in verbs
        ]
        if not routes:
            continue
        parameters = _route_parameter_names(function)
        if {"objectid", "locator"} & parameters:
            violations[f"route:{function.name}:parameters"] = sorted(parameters)
        for route in routes:
            if route.args and isinstance(route.args[0], ast.Constant):
                value = str(route.args[0].value).replace("_", "").lower()
                if "{objectid" in value or "{locator" in value:
                    violations[f"route:{function.name}:path"] = [str(route.args[0].value)]
    assert violations == {}


def test_route_input_scanner_includes_keyword_only_and_fastapi_aliases():
    tree = ast.parse("""
def route(positional, *, hidden=Query(None, alias="objectId"), other: Annotated[str, Query(alias="locator")]):
    pass
""")
    names = _route_parameter_names(tree.body[0])
    assert {"positional", "hidden", "other", "objectid", "locator"} <= names


@pytest.mark.parametrize("provider_id", ["local-bounded-v1", "Uppercase.Provider"])
def test_s3_provider_requires_lowercase_non_reserved_identity(provider_id):
    with pytest.raises(ValueError, match="Stable provider id"):
        S3Objects(provider_id, "product", FakeClient())


def test_config_secret_is_not_exposed_by_repr():
    config = S3Config("https://storage.invalid", "bucket", "ACCESS", "secret-value", "us-east-1")
    assert "secret-value" not in repr(config)


def test_locator_from_another_configured_prefix_is_retryable_unavailable():
    provider = S3Objects("s3-compatible-v1", "current", FakeClient())
    other = make_s3_locator("retired", TENANT, PROJECT, "objects", OBJECT)
    with pytest.raises(DomainError) as raised:
        provider.get(other, SHA, len(BODY))
    assert (raised.value.code, raised.value.status, raised.value.retryable) == (
        "STORE-0001",
        503,
        True,
    )


def test_locator_with_nested_configured_prefix_drift_is_retryable_unavailable():
    provider = S3Objects("s3-compatible-v1", "product", FakeClient())
    nested = make_s3_locator("product/nested", TENANT, PROJECT, "objects", OBJECT)
    with pytest.raises(DomainError) as raised:
        provider.validate_locator(nested)
    assert (raised.value.code, raised.value.status, raised.value.retryable) == (
        "STORE-0001",
        503,
        True,
    )


def test_sigv4_path_encoding_is_deterministic_and_secret_free_from_url():
    transport = FakeClient()
    # Reuse only its request recording surface; S3Client does not depend on its
    # higher-level methods.
    config = S3Config(
        "https://storage.invalid:9443", "bucket-name", "ACCESS", "secret-value", "us-east-1"
    )
    client = S3Client(config, transport)
    response = client._request(
        "GET", "prefix/a space", now=datetime(2026, 9, 28, tzinfo=timezone.utc)
    )
    assert response.status == 200
    method, url, headers, body = transport.calls[0]
    assert method == "GET" and url.endswith("/bucket-name/prefix/a%20space")
    assert "secret-value" not in url and "secret-value" not in json.dumps(headers)
    assert headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=ACCESS/")


def test_put_condition_is_signed_so_an_intermediary_cannot_strip_it():
    transport = FakeClient()
    client = S3Client(
        S3Config("https://storage.invalid", "bucket", "ACCESS", "secret", "us-east-1"),
        transport,
    )
    client.put("object", BODY, SHA)
    headers = transport.calls[0][2]
    assert headers["if-none-match"] == "*"
    assert "SignedHeaders=content-md5;host;if-none-match;x-amz-content-sha256;" in headers["authorization"]


def test_sigv4_matches_the_aws_s3_get_object_known_answer_vector():
    """AWS S3 SigV4 guide, GET Object example dated 2013-05-24."""

    empty_sha = hashlib.sha256(b"").hexdigest()
    config = S3Config(
        "https://examplebucket.s3.amazonaws.com",
        "examplebucket",
        "AKIAIOSFODNN7EXAMPLE",
        "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "us-east-1",
    )
    authorization = _authorization(
        config,
        "GET",
        "/test.txt",
        {
            "host": "examplebucket.s3.amazonaws.com",
            "range": "bytes=0-9",
            "x-amz-content-sha256": empty_sha,
            "x-amz-date": "20130524T000000Z",
        },
        b"",
    )
    assert authorization == (
        "AWS4-HMAC-SHA256 "
        "Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


# --- Provider-validated write integrity -------------------------------------

import base64  # noqa: E402
from urllib.parse import unquote, urlsplit  # noqa: E402


def _content_md5(data):
    return base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode("ascii")


class IntegrityProvider:
    """Transport-level S3 fake that checks write integrity as S3/MinIO do.

    ``check_sha256`` compares the signed x-amz-content-sha256 with the received
    body (XAmzContentSHA256Mismatch); ``check_md5`` compares Content-MD5
    (BadDigest).  Either mismatch is a 400 and stores nothing.  PUT honours
    If-None-Match: *.
    """

    def __init__(self, check_sha256=True, check_md5=True):
        self.check_sha256 = check_sha256
        self.check_md5 = check_md5
        self.objects = {}
        self.methods = []

    def request(self, method, url, headers, body):
        self.methods.append(method)
        key = unquote(urlsplit(url).path.split("/", 2)[2])
        if method == "PUT":
            if self.check_sha256 and headers["x-amz-content-sha256"] != hashlib.sha256(body).hexdigest():
                return HttpResponse(400, {}, b"")
            if self.check_md5 and "content-md5" in headers and headers["content-md5"] != _content_md5(body):
                return HttpResponse(400, {}, b"")
            if headers.get("if-none-match") == "*" and key in self.objects:
                return HttpResponse(412, {}, b"")
            self.objects[key] = (body, headers.get("x-amz-meta-content-sha256"))
            return HttpResponse(200, {}, b"")
        if method in {"GET", "HEAD"}:
            if key not in self.objects:
                return HttpResponse(404, {}, b"")
            stored, digest = self.objects[key]
            return HttpResponse(
                200, {"x-amz-meta-content-sha256": digest}, stored if method == "GET" else b""
            )
        if method == "DELETE":
            self.objects.pop(key, None)
            return HttpResponse(204, {}, b"")
        raise AssertionError(method)


class DamagingTransport:
    """Truncate the body of the next PUT after it was hashed and signed."""

    def __init__(self, provider, damage=1):
        self.provider = provider
        self.damage = damage

    def request(self, method, url, headers, body):
        if method == "PUT" and self.damage:
            self.damage -= 1
            body = body[:7]
        return self.provider.request(method, url, headers, body)


def _client(transport):
    return S3Client(
        S3Config("https://objects.example", "bucket", "AKIDEXAMPLE", "secret", "us-east-1"),
        transport=transport,
    )


def test_put_sends_a_signed_content_md5_of_the_exact_body():
    seen = []

    class Recorder:
        def request(self, method, url, headers, body):
            seen.append((method, dict(headers), body))
            return HttpResponse(200, {}, b"")

    client = _client(Recorder())
    client.put("a/b", BODY, SHA)
    client.get("a/b")
    (_, put_headers, put_body), (_, get_headers, _) = seen
    assert put_headers["content-md5"] == _content_md5(BODY) and put_body == BODY
    signed = put_headers["authorization"].split("SignedHeaders=")[1].split(",")[0].split(";")
    assert "content-md5" in signed and "x-amz-content-sha256" in signed
    assert "content-md5" not in get_headers


@pytest.mark.parametrize(
    ("check_sha256", "check_md5"),
    [(True, True), (False, True), (True, False)],
    ids=["both", "md5-only-provider", "sha256-only-provider"],
)
def test_bytes_damaged_in_transit_are_rejected_and_never_published(check_sha256, check_md5):
    provider = IntegrityProvider(check_sha256, check_md5)
    objects = store(_client(DamagingTransport(provider)))
    with pytest.raises(DomainError) as error:
        objects.put(LOCATOR, BODY, SHA)
    # The real failure stays visible and retryable; nothing reached storage,
    # so there is no residue, no read and no delete.
    assert (error.value.code, error.value.retryable) == ("STORE-0001", True)
    assert provider.objects == {}
    assert provider.methods == ["PUT"]
    # The key is still free, so an undamaged retry publishes and verifies.
    objects.put(LOCATOR, BODY, SHA)
    assert objects.get(LOCATOR, SHA, len(BODY)) == BODY


def test_a_damaged_put_never_disturbs_a_concurrent_writers_object():
    provider = IntegrityProvider()
    store(_client(provider)).put(LOCATOR, BODY, SHA)
    different = b"a concurrent writer's different bytes"
    with pytest.raises(DomainError) as error:
        store(_client(DamagingTransport(provider))).put(
            LOCATOR, different, hashlib.sha256(different).hexdigest()
        )
    assert error.value.code == "STORE-0001"
    assert store(_client(provider)).get(LOCATOR, SHA, len(BODY)) == BODY
    assert "DELETE" not in provider.methods


def test_a_provider_that_checks_neither_digest_still_cannot_hide_the_failure():
    # Provider limitation: without either check the damaged bytes are
    # published.  The read-back still reports VERIFY-0010 and the residue is
    # left in place rather than deleted.
    provider = IntegrityProvider(check_sha256=False, check_md5=False)
    with pytest.raises(DomainError) as error:
        store(_client(DamagingTransport(provider))).put(LOCATOR, BODY, SHA)
    assert (error.value.code, error.value.status) == ("VERIFY-0010", 422)
    assert provider.objects[LOCATOR][0] == BODY[:7]
    assert provider.methods == ["PUT", "GET"]


# ---------------------------------------------------------------------------
# Exact-generation recovery (OBJ-04 success-partial) through S3 versioning.


class VersionedStore:
    """In-memory S3 bucket: create-only PUTs, delete markers, version removal.

    ``mode`` is ``enabled`` (unique version ids), ``suspended`` (the shared
    ``null`` id, reported in the header) or ``unversioned`` (no header).
    ``stored`` maps the body this request sends to what the provider durably
    keeps.  ``read`` damages every GET response in transit, never the store.
    """

    def __init__(self, mode="enabled", damage_next=False, read=None, meta=None):
        self.mode = mode
        self.damage_next = damage_next
        self.read = read or (lambda response, version_id: response)
        self.meta = meta or (lambda response, version_id: response)
        self.stacks = {}
        self.calls = []
        self.counter = 0

    def current(self, key):
        stack = self.stacks.get(key, [])
        return stack[-1] if stack and not stack[-1].get("marker") else None

    def _version(self, key, version_id):
        if version_id is None:
            return self.current(key)
        return next(
            (
                item
                for item in self.stacks.get(key, [])
                if item["id"] == version_id and not item.get("marker")
            ),
            None,
        )

    def _version_id(self):
        if self.mode != "enabled":
            return "null"
        self.counter += 1
        return f"3HL4kqtJlcpXroDTDmJ+rmSpXd3dIbrHY+MTRCxf3vjVBH40Nr8X8gdRQBpUMLU{self.counter}"

    def _headers(self, version):
        headers = {
            "ETag": f'"{_md5(version["body"])}"',
            "x-amz-meta-content-sha256": version["meta"],
            "Content-Length": str(len(version["body"])),
        }
        if self.mode != "unversioned":
            headers["x-amz-version-id"] = version["id"]
        return headers

    def put(self, key, body, digest):
        self.calls.append(("PUT", key))
        if self.current(key) is not None:
            return HttpResponse(412, {}, b"")
        stored = body[:7] if self.damage_next else body
        self.damage_next = False
        stack = self.stacks.setdefault(key, [])
        version = {"id": self._version_id(), "body": stored, "meta": digest}
        if version["id"] == "null":
            stack[:] = [item for item in stack if item["id"] != "null"]
        stack.append(version)
        headers = {k: v for k, v in self._headers(version).items() if k in {"ETag", "x-amz-version-id"}}
        return HttpResponse(200, headers, b"")

    def get(self, key, version_id=None):
        self.calls.append(("GET", key) if version_id is None else ("GET", key, version_id))
        version = self._version(key, version_id)
        if version is None:
            return HttpResponse(404, {}, b"")
        return self.read(HttpResponse(200, self._headers(version), version["body"]), version_id)

    def head(self, key, version_id=None):
        self.calls.append(("HEAD", key) if version_id is None else ("HEAD", key, version_id))
        version = self._version(key, version_id)
        if version is None:
            return HttpResponse(404, {}, b"")
        return self.meta(HttpResponse(200, self._headers(version), b""), version_id)

    def delete(self, key, version_id=None):
        self.calls.append(("DELETE", key) if version_id is None else ("DELETE", key, version_id))
        stack = self.stacks.setdefault(key, [])
        if version_id is not None:
            stack[:] = [item for item in stack if item["id"] != version_id]
        elif self.mode == "enabled":
            stack.append({"id": self._version_id(), "marker": True})
        else:
            stack[:] = [item for item in stack if item["id"] != "null"]
        return HttpResponse(204, {}, b"")

    def deletes(self):
        return [call for call in self.calls if call[0] == "DELETE"]


def test_own_truncated_generation_is_removed_by_exact_version_and_the_fault_stays_visible():
    client = VersionedStore(damage_next=True)
    provider = store(client)
    verify_failure(provider)
    own = client.calls[2][2]
    assert client.calls == [
        ("PUT", LOCATOR),
        ("GET", LOCATOR),
        ("HEAD", LOCATOR, own),
        ("GET", LOCATOR, own),
        ("DELETE", LOCATOR, own),
    ]
    assert client.stacks[LOCATOR] == [] and provider.exists(LOCATOR) is False
    # Nothing of the request survives, so an honest retry can now publish.
    provider.put(LOCATOR, BODY, SHA)
    assert provider.get(LOCATOR, SHA, len(BODY)) == BODY


@pytest.mark.parametrize("remover", ["delete-marker", "exact-version"])
def test_a_later_same_etag_writer_survives_exact_version_recovery(remover):
    # Codex's 9dedae3d reproduction on a versioned bucket: after this request
    # stored truncated bytes another actor removes them and a later writer
    # publishes identical bytes with the same ETag and verifies its read.
    client = VersionedStore(damage_next=True)
    provider = store(client)
    later = store(client)
    truncated_sha = hashlib.sha256(TRUNCATED).hexdigest()
    observed = {}
    original_get = client.get

    def get_then_replace(key, version_id=None):
        response = original_get(key, version_id)
        client.get = original_get
        observed["etag"] = response.headers["etag"]
        observed["own"] = response.headers["x-amz-version-id"]
        if remover == "delete-marker":
            client.stacks[key].append({"id": "marker-by-another-actor", "marker": True})
        else:
            client.stacks[key] = [v for v in client.stacks[key] if v["id"] != observed["own"]]
        later.put(LOCATOR, TRUNCATED, truncated_sha)
        return response

    client.get = get_then_replace
    verify_failure(provider)

    survivor = client.current(LOCATOR)
    assert survivor["id"] != observed["own"]
    assert f'"{_md5(survivor["body"])}"' == observed["etag"]
    assert later.get(LOCATOR, truncated_sha, len(TRUNCATED)) == TRUNCATED
    assert [call for call in client.deletes() if len(call) == 2] == []
    assert all(call[2] == observed["own"] for call in client.deletes())
    assert observed["own"] not in [v["id"] for v in client.stacks[LOCATOR]]
    # A retry of the original body meets the later writer's object: an honest
    # conflict that removes nothing.
    before = list(client.deletes())
    with pytest.raises(DomainError) as error:
        provider.put(LOCATOR, BODY, SHA)
    assert error.value.code == "STORE-0005"
    assert client.deletes() == before
    assert later.get(LOCATOR, truncated_sha, len(TRUNCATED)) == TRUNCATED


def _truncate_every_read(response, version_id):
    return HttpResponse(200, response.headers, response.body[:7])


def _strip_digest_metadata(response, version_id):
    headers = {k: v for k, v in response.headers.items() if k != "x-amz-meta-content-sha256"}
    return HttpResponse(200, headers, response.body)


@pytest.mark.parametrize(
    "read",
    [_truncate_every_read, _strip_digest_metadata],
    ids=["truncated-version-get", "missing-digest-metadata"],
)
def test_an_intact_generation_survives_reads_damaged_in_transit(read):
    # Codex regressions on 6ad7cf23: the stored generation is intact but the
    # exact-version GET arrives truncated, or every read loses the digest
    # metadata.  A read is not independent proof of durable corruption.
    client = VersionedStore(read=read)
    provider = store(client)
    verify_failure(provider)
    assert client.deletes() == []
    own = client.current(LOCATOR)
    assert own["body"] == BODY and own["meta"] == SHA
    # Once reads are healthy the same generation verifies and a retry is an
    # idempotent success over the preserved bytes.
    client.read = lambda response, version_id: response
    provider.put(LOCATOR, BODY, SHA)
    assert provider.get(LOCATOR, SHA, len(BODY)) == BODY
    assert client.current(LOCATOR) is own and client.deletes() == []


def test_same_size_corruption_lacks_independent_proof_and_abstains():
    client = VersionedStore()
    original_put = client.put

    def flip_one_byte(key, body, digest):
        return original_put(key, bytes([body[0] ^ 1]) + body[1:], digest)

    client.put = flip_one_byte
    verify_failure(store(client))
    assert client.deletes() == []
    assert client.current(LOCATOR)["body"] != BODY
    assert [call[0] for call in client.calls] == ["PUT", "GET", "HEAD"]


@pytest.mark.parametrize("mode", ["suspended", "unversioned"])
def test_without_a_unique_version_identity_put_abstains_and_reports(mode):
    client = VersionedStore(mode=mode, damage_next=True)
    verify_failure(store(client))
    assert client.deletes() == []
    assert client.current(LOCATOR)["body"] == TRUNCATED
    assert [call[0] for call in client.calls] == ["PUT", "GET"]


VERSION = "3sL4kqtJlcpXroDTDmJ+rmSpXd3dIbrHY+MTRCxf3vjVBH40Nr8X8gdRQBpUMLUo"
TRUNCATED_ETAG = f'"{_md5(TRUNCATED)}"'
TRUNCATED_HEAD = HttpResponse(
    200,
    {"x-amz-version-id": VERSION, "content-length": str(len(TRUNCATED)), "etag": TRUNCATED_ETAG},
    b"",
)
TRUNCATED_READ = HttpResponse(
    200,
    {
        "x-amz-version-id": VERSION,
        "x-amz-meta-content-sha256": SHA,
        "content-length": str(len(TRUNCATED)),
        "etag": TRUNCATED_ETAG,
    },
    TRUNCATED,
)


def _versioned_fake(version_read=TRUNCATED_READ, version_head=TRUNCATED_HEAD):
    client = FakeClient()
    client.put_response = HttpResponse(200, {"x-amz-version-id": VERSION, "etag": TRUNCATED_ETAG}, b"")
    current = HttpResponse(200, {"x-amz-meta-content-sha256": SHA}, TRUNCATED)

    def answer(kind, key, version_id, response):
        client.calls.append((kind, key) if version_id is None else (kind, key, version_id))
        if isinstance(response, BaseException):
            raise response
        return response

    client.get = lambda key, version_id=None: answer(
        "GET", key, version_id, current if version_id is None else version_read
    )
    client.head = lambda key, version_id=None: answer(
        "HEAD", key, version_id, client.head_response if version_id is None else version_head
    )
    return client


def _calls(client):
    return [call[0] for call in client.calls]


def test_proven_truncation_removes_exactly_the_own_version():
    client = _versioned_fake()
    verify_failure(store(client))
    assert client.calls[1:] == [
        ("GET", LOCATOR),
        ("HEAD", LOCATOR, VERSION),
        ("GET", LOCATOR, VERSION),
        ("DELETE", LOCATOR, VERSION),
    ]


def _head(**headers):
    return HttpResponse(200, headers, b"")


@pytest.mark.parametrize(
    "version_head",
    [
        HttpResponse(404, {}, b""),
        HttpResponse(500, {}, b""),
        OSError("head down"),
        _head(**{"x-amz-version-id": "someone-else", "content-length": "7"}),
        _head(**{"content-length": "7"}),
        _head(**{"x-amz-version-id": VERSION}),
        _head(**{"x-amz-version-id": VERSION, "content-length": ""}),
        _head(**{"x-amz-version-id": VERSION, "content-length": "seven"}),
        _head(**{"x-amz-version-id": VERSION, "content-length": "-7"}),
        _head(**{"x-amz-version-id": VERSION, "content-length": "07"}),
        _head(**{"x-amz-version-id": VERSION, "content-length": str(len(BODY))}),
    ],
    ids=[
        "404", "500", "raises", "other-version", "version-unconfirmed", "no-size",
        "empty-size", "text-size", "negative-size", "noncanonical-size", "expected-size",
    ],
)
def test_no_provider_size_proof_means_no_removal(version_head):
    client = _versioned_fake(version_head=version_head)
    verify_failure(store(client))
    assert _calls(client) == ["PUT", "GET", "HEAD"]


@pytest.mark.parametrize(
    "version_read",
    [
        HttpResponse(404, {}, b""),
        HttpResponse(500, {}, b""),
        OSError("read down"),
        HttpResponse(200, {"x-amz-version-id": "someone-else"}, TRUNCATED),
        HttpResponse(200, {}, TRUNCATED),
        HttpResponse(200, {"x-amz-version-id": VERSION}, TRUNCATED[:3]),
        HttpResponse(200, {"x-amz-version-id": VERSION}, BODY),
    ],
    ids=[
        "404", "500", "raises", "other-version", "version-unconfirmed",
        "read-shorter-than-size", "read-disagrees-with-size",
    ],
)
def test_a_read_that_does_not_corroborate_the_size_proof_means_no_removal(version_read):
    client = _versioned_fake(version_read=version_read)
    verify_failure(store(client))
    assert _calls(client) == ["PUT", "GET", "HEAD", "GET"]


@pytest.mark.parametrize("outcome", [HttpResponse(403, {}, b""), OSError("delete down")], ids=["403", "raises"])
def test_a_failed_exact_removal_still_surfaces_the_fault(outcome):
    client = _versioned_fake()

    def delete(key, version_id=None):
        client.calls.append(("DELETE", key, version_id))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    client.delete = delete
    verify_failure(store(client))
    assert [call for call in client.calls if call[0] == "DELETE"] == [("DELETE", LOCATOR, VERSION)]


@pytest.mark.parametrize("bad", ["", "null", "has space", "x" * 1025, None])
def test_only_a_concrete_version_id_identifies_the_own_generation(bad):
    client = _versioned_fake()
    client.put_response = HttpResponse(200, {} if bad is None else {"x-amz-version-id": bad}, b"")
    verify_failure(store(client))
    assert [call[0] for call in client.calls] == ["PUT", "GET"]


@pytest.mark.parametrize(
    "outcome",
    [HttpResponse(412, {"x-amz-version-id": VERSION}, b""), HttpResponse(503, {"x-amz-version-id": VERSION}, b"")],
    ids=["412", "503"],
)
def test_an_unacknowledged_put_never_claims_a_generation(outcome):
    client = _versioned_fake()
    client.put_response = outcome
    with pytest.raises(DomainError) as error:
        store(client).put(LOCATOR, BODY, SHA)
    assert error.value.code == "STORE-0005"
    assert [call[0] for call in client.calls] == ["PUT", "GET"]


def test_version_scoped_requests_sign_the_canonical_query():
    transport = FakeClient()
    client = S3Client(
        S3Config("https://objects.example", "bucket", "AKID", "secret", "us-east-1"), transport
    )
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    client._request("GET", LOCATOR, now=now, query={"versionId": "a/b+c="})
    client._request("GET", LOCATOR, now=now)
    (_, versioned_url, versioned, _), (_, plain_url, plain, _) = transport.calls
    assert versioned_url == plain_url + "?versionId=a%2Fb%2Bc%3D"
    assert versioned["authorization"] != plain["authorization"]
    client.get(LOCATOR, version_id=VERSION)
    client.head(LOCATOR, version_id=VERSION)
    client.delete(LOCATOR, version_id=VERSION)
    client.get(LOCATOR)
    client.head(LOCATOR)
    methods = [(call[0], call[1].partition("?")[2]) for call in transport.calls[2:]]
    encoded = "versionId=" + VERSION.replace("+", "%2B")
    assert methods == [
        ("GET", encoded), ("HEAD", encoded), ("DELETE", encoded), ("GET", ""), ("HEAD", ""),
    ]


@pytest.mark.parametrize(
    "query, signature",
    [
        ({"lifecycle": ""}, "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"),
        (
            {"prefix": "J", "max-keys": "2"},
            "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7",
        ),
    ],
    ids=["get-bucket-lifecycle", "list-objects"],
)
def test_query_signing_matches_the_aws_s3_known_answer_vectors(query, signature):
    """AWS S3 SigV4 guide, GET Bucket Lifecycle and List Objects examples."""

    from inv.s3_client import _canonical_query

    config = S3Config(
        "https://examplebucket.s3.amazonaws.com",
        "examplebucket",
        "AKIAIOSFODNN7EXAMPLE",
        "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "us-east-1",
    )
    authorization = _authorization(
        config,
        "GET",
        "/",
        {
            "host": "examplebucket.s3.amazonaws.com",
            "x-amz-content-sha256": hashlib.sha256(b"").hexdigest(),
            "x-amz-date": "20130524T000000Z",
        },
        b"",
        _canonical_query(query),
    )
    assert authorization.endswith("Signature=" + signature)


# ---------------------------------------------------------------------------
# Complete, unambiguous full-version evidence (Codex review of 8ad63602).


def _ranged(response, version_id, size=len(TRUNCATED)):
    """An intermediary answers 200 but describes only a leading range."""

    if version_id is None:
        return response
    headers = {
        **response.headers,
        "content-length": str(size),
        "content-range": f"bytes 0-{size - 1}/{len(BODY)}",
    }
    return HttpResponse(200, headers, response.body[:size])


def _short_length(response, version_id):
    """HEAD metadata cut to the truncated size with no partial marker."""

    if version_id is None:
        return response
    return HttpResponse(200, {**response.headers, "content-length": str(len(TRUNCATED))}, response.body)


def _short_read(length_header):
    def damage(response, version_id):
        if version_id is None:
            return response
        headers = {k: v for k, v in response.headers.items() if k != "content-length"}
        if length_header is not None:
            headers["content-length"] = length_header
        return HttpResponse(200, headers, response.body[: len(TRUNCATED)])

    return damage


@pytest.mark.parametrize(
    "meta, read",
    [
        (_ranged, _short_read(str(len(TRUNCATED)))),
        (_short_length, _ranged),
        (_ranged, _ranged),
        (_short_length, _short_read(None)),
        (_short_length, _short_read(str(len(BODY)))),
    ],
    ids=[
        "content-range-on-head",
        "content-range-on-get",
        "content-range-on-both",
        "absent-get-length",
        "inconsistent-get-length",
    ],
)
def test_intact_storage_survives_partial_or_length_damaged_answers(meta, read):
    # The stored generation is whole; only the version-scoped answers are
    # ranged or shortened on the way.  8ad63602 accepted the matching short
    # size from HEAD and GET as proof and deleted the intact version.
    client = VersionedStore(meta=meta, read=read)
    provider = store(client)
    original_get = client.get

    def damaged_current_read(key, version_id=None):
        response = original_get(key, version_id)
        if version_id is None:
            return HttpResponse(200, response.headers, response.body[: len(TRUNCATED)])
        return response

    client.get = damaged_current_read
    verify_failure(provider)
    assert client.deletes() == []
    own = client.current(LOCATOR)
    assert own["body"] == BODY and own["meta"] == SHA
    client.get = original_get
    client.meta = lambda response, version_id: response
    client.read = lambda response, version_id: response
    provider.put(LOCATOR, BODY, SHA)
    assert client.current(LOCATOR) is own and client.deletes() == []


def _evidence(
    head_headers=None,
    read_headers=None,
    drop_head=(),
    drop_read=(),
    body=TRUNCATED,
    receipt_headers=None,
    drop_receipt=(),
):
    head = {k: v for k, v in {**TRUNCATED_HEAD.headers, **(head_headers or {})}.items() if k not in drop_head}
    read = {k: v for k, v in {**TRUNCATED_READ.headers, **(read_headers or {})}.items() if k not in drop_read}
    client = _versioned_fake(
        version_read=HttpResponse(200, read, body), version_head=HttpResponse(200, head, b"")
    )
    receipt = {
        k: v
        for k, v in {**client.put_response.headers, **(receipt_headers or {})}.items()
        if k not in drop_receipt
    }
    client.put_response = HttpResponse(200, receipt, b"")
    return client


def _sha256_b64(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def _removed(client):
    return [call for call in client.calls if call[0] == "DELETE"] == [("DELETE", LOCATOR, VERSION)]


@pytest.mark.parametrize(
    "client",
    [
        lambda: _evidence(),
        lambda: _evidence(
            head_headers={"etag": TRUNCATED_ETAG.upper()},
            read_headers={"etag": TRUNCATED_ETAG.upper()},
            receipt_headers={"etag": TRUNCATED_ETAG.upper()},
        ),
        lambda: _evidence(read_headers={"x-amz-checksum-sha256": _sha256_b64(TRUNCATED)}),
        lambda: _evidence(
            head_headers={"x-amz-checksum-type": "FULL_OBJECT", "x-amz-checksum-sha256": _sha256_b64(TRUNCATED)}
        ),
        lambda: _evidence(
            read_headers={
                "x-amz-checksum-crc32": base64.b64encode(
                    zlib.crc32(TRUNCATED).to_bytes(4, "big")
                ).decode()
            }
        ),
        lambda: _evidence(read_headers={"content-encoding": "identity"}),
    ],
    ids=["etag-only", "uppercase-etag", "matching-sha256", "full-object-sha256-on-head", "matching-crc32", "identity-encoding"],
)
def test_complete_consistent_full_version_evidence_removes_the_own_version(client):
    client = client()
    verify_failure(store(client))
    assert _removed(client)


@pytest.mark.parametrize(
    "client",
    [
        lambda: _evidence(head_headers={"content-range": "bytes 0-6/22"}),
        lambda: _evidence(read_headers={"content-range": "bytes 0-6/7"}),
        lambda: _evidence(head_headers={"content-encoding": "gzip"}),
        lambda: _evidence(read_headers={"content-encoding": "gzip"}),
        lambda: _evidence(drop_read=("content-length",)),
        lambda: _evidence(read_headers={"content-length": str(len(BODY))}),
        lambda: _evidence(read_headers={"content-length": "07"}),
        lambda: _evidence(drop_read=("etag",)),
        lambda: _evidence(drop_head=("etag",)),
        lambda: _evidence(head_headers={"etag": f'"{_md5(BODY)}"'}),
        lambda: _evidence(head_headers={"etag": "W/" + TRUNCATED_ETAG}, read_headers={"etag": "W/" + TRUNCATED_ETAG}),
        lambda: _evidence(
            head_headers={"etag": f'"{_md5(TRUNCATED)}-1"'}, read_headers={"etag": f'"{_md5(TRUNCATED)}-1"'}
        ),
        lambda: _evidence(
            head_headers={"etag": f'"{_md5(BODY)}"'}, read_headers={"etag": f'"{_md5(BODY)}"'}
        ),
        lambda: _evidence(read_headers={"x-amz-checksum-sha256": _sha256_b64(BODY)}),
        lambda: _evidence(head_headers={"x-amz-checksum-sha256": _sha256_b64(BODY)}),
        lambda: _evidence(read_headers={"x-amz-checksum-sha256": "not base64!"}),
        lambda: _evidence(read_headers={"x-amz-checksum-crc32c": "AAAAAA=="}),
        lambda: _evidence(read_headers={"x-amz-checksum-type": "COMPOSITE"}),
        lambda: _evidence(
            head_headers={"etag": f'"{_md5(TRUNCATED[:3])}"'},
            read_headers={"etag": f'"{_md5(TRUNCATED[:3])}"'},
            body=TRUNCATED[:3],
        ),
    ],
    ids=[
        "content-range-head", "content-range-get", "encoded-head", "encoded-get",
        "absent-get-length", "get-length-disagrees-with-body", "noncanonical-get-length",
        "no-etag-on-get", "no-etag-on-head", "etags-differ", "weak-etag", "multipart-etag",
        "etag-disagrees-with-body", "sha256-disagrees-on-get", "sha256-disagrees-on-head",
        "malformed-checksum", "unverifiable-checksum", "composite-checksum",
        "get-body-shorter-than-its-length",
    ],
)
def test_ambiguous_or_inconsistent_evidence_abstains(client):
    client = client()
    verify_failure(store(client))
    assert [call[0] for call in client.calls] in (["PUT", "GET", "HEAD"], ["PUT", "GET", "HEAD", "GET"])


# ---------------------------------------------------------------------------
# The acknowledged PUT receipt is retained, required evidence (Codex review
# of b3731ad0).


def _probes_describe_truncation(response, version_id):
    """A cache or proxy answers the exact-version query with a whole,
    self-consistent description of the truncated bytes."""

    if version_id is None:
        return response
    headers = {
        **response.headers,
        "content-length": str(len(TRUNCATED)),
        "etag": TRUNCATED_ETAG,
    }
    return HttpResponse(200, headers, response.body[: len(TRUNCATED)] if response.body else b"")


def test_intact_storage_survives_probes_that_contradict_the_put_validator():
    # The provider stored the whole body and acknowledged it with ETag
    # md5(BODY).  Both exact-version probes then agree on a complete,
    # internally consistent truncated object; b3731ad0 deleted the intact
    # version on that alone.  The receipt contradicts the probes, so abstain.
    client = VersionedStore(meta=_probes_describe_truncation, read=_probes_describe_truncation)
    provider = store(client)
    original_get = client.get

    def damaged_current_read(key, version_id=None):
        response = original_get(key, version_id)
        if version_id is None:
            return HttpResponse(200, response.headers, response.body[: len(TRUNCATED)])
        return response

    client.get = damaged_current_read
    verify_failure(provider)
    assert client.deletes() == []
    own = client.current(LOCATOR)
    assert own["body"] == BODY and own["meta"] == SHA
    client.get = original_get
    client.meta = lambda response, version_id: response
    client.read = lambda response, version_id: response
    provider.put(LOCATOR, BODY, SHA)
    assert client.current(LOCATOR) is own and client.deletes() == []


def test_genuinely_truncated_storage_with_a_corroborating_receipt_is_removed():
    # Positive control: the provider durably kept the truncated bytes and
    # its own PUT receipt, HEAD and GET all describe exactly those bytes.
    client = VersionedStore(damage_next=True)
    receipts = []
    original_put = client.put

    def recording_put(key, body, digest):
        response = original_put(key, body, digest)
        receipts.append(response)
        return response

    client.put = recording_put
    provider = store(client)
    verify_failure(provider)
    own = receipts[0].headers["x-amz-version-id"]
    assert receipts[0].headers["etag"] == TRUNCATED_ETAG
    assert client.deletes() == [("DELETE", LOCATOR, own)]
    assert provider.exists(LOCATOR) is False


@pytest.mark.parametrize(
    "client",
    [
        lambda: _evidence(drop_receipt=("etag",)),
        lambda: _evidence(receipt_headers={"etag": f'"{_md5(BODY)}"'}),
        lambda: _evidence(receipt_headers={"etag": "W/" + TRUNCATED_ETAG}),
        lambda: _evidence(receipt_headers={"etag": f'"{_md5(TRUNCATED)}-1"'}),
        lambda: _evidence(receipt_headers={"etag": TRUNCATED_ETAG.upper()}),
        lambda: _evidence(receipt_headers={"x-amz-checksum-sha256": _sha256_b64(BODY)}),
        lambda: _evidence(receipt_headers={"x-amz-checksum-crc32c": "AAAAAA=="}),
        lambda: _evidence(receipt_headers={"x-amz-checksum-type": "COMPOSITE"}),
    ],
    ids=[
        "receipt-without-etag", "receipt-validator-of-intact-body", "weak-receipt-etag",
        "multipart-receipt-etag", "receipt-etag-spelled-differently", "receipt-sha256-of-intact-body",
        "unverifiable-receipt-checksum", "composite-receipt-checksum",
    ],
)
def test_a_conflicting_or_absent_receipt_abstains(client):
    client = client()
    verify_failure(store(client))
    assert [call[0] for call in client.calls] == ["PUT", "GET", "HEAD", "GET"]


def test_a_receipt_checksum_that_corroborates_the_bytes_is_accepted():
    client = _evidence(receipt_headers={"x-amz-checksum-sha256": _sha256_b64(TRUNCATED)})
    verify_failure(store(client))
    assert _removed(client)
