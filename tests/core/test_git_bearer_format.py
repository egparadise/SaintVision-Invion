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


@pytest.mark.parametrize("prefix",["gh"+name+"_" for name in "pousr"]+["github_"+"pat_", "Authorization: token "])
def test_provider_values_are_fully_filtered(prefix):
    import base64
    from inv.terminal import TerminalText
    value = prefix+"z"*3000+"._~+/-b=="
    line = (value+"\n").encode()
    assert recognised_secrets(value)
    for out in (redact_text(value)[0], redact_credentials(value), RedactionSanitizer.sanitize_str(value),
                TerminalText().accept(dict(dataBase64=base64.b64encode(line), cursor=len(line)))):
        assert "zzzz" not in out and "b==" not in out


@pytest.mark.parametrize("text",["a bearer credential is required", "Send a Bearer token in the header",
                                  "src/project/main.py", "b"*64])
def test_prose_and_identifiers_are_not_secrets(text):
    assert not recognised_secrets(text)
    assert redact_text(text) == (text,False)


@pytest.mark.parametrize("prefix", ["Bearer%20gh"+c+"_" for c in "pousr"]+["Bearer%20github_"+"pat_", "Authorization: token "])
def test_adjacent_provider_tokens_in_terminal_and_browser(prefix):
    import base64
    from inv.terminal import TerminalText
    from tools.verify_five_node_browser_acceptance import sanitize_evidence_data
    value = prefix + "z"*700 + "._~+/-b=="
    line = (value+"\n").encode()
    for result in (sanitize_evidence_data(value), TerminalText().accept(
            dict(dataBase64=base64.b64encode(line), cursor=len(line)))):
        assert "zzzz" not in result and "b==" not in result
    safe = "src/project/main.py " + "a"*64
    assert sanitize_evidence_data(safe) == safe
