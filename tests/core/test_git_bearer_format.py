"""Synthetic-only file and diagnostic cases."""
import pytest
from inv.errors import DomainError
from inv.remote_git import _credential
from saintvision.adapters.reference import recognised_secrets, redact_text
from tools.observe_portal_login_journey import RedactionSanitizer
from tools.run_s04_fe_matrix import redact_credentials


@pytest.mark.parametrize("size",[20,513,4096])
def test_complete_bearer_format(tmp_path,size):
    path = tmp_path / "synthetic"
    value = "a"*(size-9)+"._~+/-b=="
    path.write_bytes(value.encode()+b"\r\n")
    path.chmod(0o600)
    assert _credential(str(path)) == value
    header = "Authorization: Bearer "+value
    assert "bearer" in recognised_secrets(header)
    for output in (redact_text(header)[0],RedactionSanitizer.sanitize_str(header),redact_credentials(header)):
        assert "aaaa" not in output and "b==" not in output and "~" not in output


@pytest.mark.parametrize("raw",[b"a"*19,b"a"*4097,b"a"*20+b"\n\n",b"a"*20+b"\x00",
                                b" "*2+b"a"*20,b"a"*20+b" b",b"a"*20+b"\r\nx",b"a"*20+b"=b"])
def test_malformed_token_is_not_echoed(tmp_path,raw):
    path = tmp_path / "synthetic"
    path.write_bytes(raw)
    path.chmod(0o600)
    with pytest.raises(DomainError, match="AUTH-0071") as error:
        _credential(str(path))
    assert "aaaa" not in str(error.value)
