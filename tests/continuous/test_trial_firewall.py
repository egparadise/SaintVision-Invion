from trial_firewall import check,NOTICE,DEFAULT,sha256

def test_review():
    addr="192.0.2.1"
    wall=dict(pc3=addr,ports="34501,34502")
    def run(a="",b="",error=0,drift="",prefix="",missing="",extra="",badpin=False):
        text=f"FROM {addr} PORTS 34501,34502\n== nft\n{prefix}== iptables-save\n{a}\n== iptables-legacy-save\n{b}".rstrip("\n")+"\n"
        text=text.replace(missing,"")
        pin="0"*64 if badpin else sha256(text.encode()).hexdigest()
        def read(cmd,stdin):
            if "nft" in cmd:return error,drift
            x=b if "legacy" in cmd else a
            return 0,(x.replace("ACCEPT ","ACCEPT [0:0]")+"\n") if x else ""
        c=dict(prepare_inputs=dict(firewall=wall),channels=dict(pc1=read))
        return check(c,text+f"RULES_SHA256 {pin}\n{NOTICE}\n종료 코드 3\n"+extra)
    assert run() and run(DEFAULT,DEFAULT)
    for args in (dict(error=127),dict(error=1),dict(drift="table ip filter\n"),dict(a="-A INPUT -j DROP"),dict(b=":INPUT DROP"),dict(prefix="table ip test\n"),dict(extra="warning"),dict(missing="== nft\n"),dict(missing="== iptables-legacy-save\n"),dict(badpin=True)):
        assert not run(**args),args
if __name__=="__main__":
    test_review()
    print("FIREWALL_REVIEW 2 accepted 10 refused")
