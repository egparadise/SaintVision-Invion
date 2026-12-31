from callback import CALLBACK,manage
import pytest,json
def test_checks():
    row=dict(id="lab",clientId="sv-portal",standardFlowEnabled=True,publicClient=True,redirectUris=["https://example.test/portal"])
    def run(args,body=None):
        if body:
            assert args==["update","clients/lab","-f","-"]
            row.update(json.loads(body))
        return json.dumps([row])
    for op in ("check-off","add","check-on","add","remove","check-off"):
        manage(run,op)
    assert row["redirectUris"]==["https://example.test/portal"]
    for x in ("http://localhost:3005/*","http://127.0.0.1:3005/*","http://127.0.0.1:3005/other","https://example.test/*"):
        row["redirectUris"]=[x]
        with pytest.raises(ValueError):manage(run,"add")
        assert row["redirectUris"]==[x]
