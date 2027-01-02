import io,json,unittest
from unittest.mock import patch
import restore
class Events(unittest.TestCase):
    def test_cutoff_pages_and_other(self):
        class Local:
            def open(self,req,timeout):
                u=restore.urllib.parse.urlsplit(req.full_url);p=u.path
                q=restore.urllib.parse.parse_qs(u.query)
                if p.endswith("/token"):value={"access_token":"synthetic-only"}
                elif p=="/admin/realms":value=[{"realm":r} for r in ("master","saintvision","x","y")]
                elif p.endswith("users/count"):value=3
                elif q["operationTypes"]==["UPDATE"] and "saintvision" in p:
                    value=([{"time":11,"operationType":"UPDATE"}]*100 if q["first"]==["0"] else [{"time":9,"operationType":"UPDATE"}])
                else:value=[]
                return io.BytesIO(json.dumps(value).encode())
        with patch.object(restore.urllib.request,"build_opener",return_value=Local()):
            self.assertEqual(restore.count_api("http://127.0.0.1","fixture","fixture",10),
                {"master":(2,None,True),"saintvision":(3,9,False),"other":(6,None,True)})
if __name__=="__main__":unittest.main(verbosity=2)

