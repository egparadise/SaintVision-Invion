import copy
import unittest
from observer_client import provision

class Api:
    def __init__(self):
        self.client=None
        self.roles=[]
        self.bind={}
        self.writes=[]
    def __call__(self,method,path,data=None):
        if self.client:
            path=path.replace(self.client["id"],"c")
        if method!="GET":
            self.writes.append((method,path))
            if path=="clients":
                self.client=copy.deepcopy(data)
            elif path=="clients/c/roles":self.roles=[dict(id="r",composite=False,**data)]
            elif path in ("users/u/role-mappings/clients/c","clients/c/scope-mappings/clients/c"):self.bind[path]=data
            else:raise AssertionError("unapproved write")
            return None
        if path=="clients?clientId=realm-management":return [{"clientId":"realm-management","id":"admin"}]
        if path=="users/u/role-mappings":return {"clientMappings":{"fixture":{}}}
        if path=="users/u/role-mappings/clients/admin/composite":return []
        if path.startswith("clients?"):return [self.client] if self.client else []
        if path=="client-scopes":return [{"id":"s","name":"allowed","protocol":"openid-connect"}]
        if path=="clients/c/default-client-scopes":return [{"id":"s","name":"allowed"}]
        if path=="clients/c/optional-client-scopes":return []
        if path=="clients/c":return self.client
        if path=="clients/c/roles":return self.roles
        if path=="clients/c/service-account-user":return dict(id="u",username="service-account-fixture",serviceAccountClientId="fixture")
        return self.bind[path]

class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.api=Api()
    def apply(self):return provision(self.api,"fixture","allowed","aud","realm")
    def test_only_new_client_binding(self):
        self.assertTrue(self.apply().startswith("clients/"))
        self.assertEqual(len(self.api.writes),4)
        self.api.writes.clear()
        with self.assertRaises(ValueError):self.apply()
        self.assertEqual(self.api.writes,[])
    def test_existing_drift_never_overwritten(self):
        self.apply()
        self.api.client["directAccessGrantsEnabled"]=True
        self.api.writes.clear()
        with self.assertRaises(ValueError):self.apply()
        self.assertFalse(self.api.writes)
    def test_uuid_swapped_after_create(self):
        def replaced(method,path,data=None):
            result=self.api(method,path,data)
            if method=="POST" and path=="clients":self.api.client["id"]="replacement"
            return result
        with self.assertRaises(ValueError):provision(replaced,"fixture","allowed","aud","realm")
        self.assertEqual(self.api.writes,[("POST","clients")])

    def test_foreign_role_denied(self):
        self.apply()
        self.api.bind["users/u/role-mappings/clients/c"]=[{"id":"foreign"}]
        with self.assertRaises(ValueError):self.apply()

