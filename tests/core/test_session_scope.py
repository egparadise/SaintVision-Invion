"""All business routes must finish generator dependencies before sending headers."""
from importlib import import_module
from inspect import isasyncgenfunction, isgeneratorfunction
from pkgutil import iter_modules

from fastapi import APIRouter
from fastapi.routing import APIRoute

from saintvision.api import v1
from saintvision.api.deps import get_session, get_write_session


def dependencies(dependant):
    for child in dependant.dependencies:
        yield child
        yield from dependencies(child)


def session_routes():
    for module in iter_modules(v1.__path__, v1.__name__ + "."):
        for router in vars(import_module(module.name)).values():
            if not isinstance(router, APIRouter):
                continue
            for route in router.routes:
                if not isinstance(route, APIRoute):
                    continue
                for dep in dependencies(route.dependant):
                    if isgeneratorfunction(dep.call) or isasyncgenfunction(dep.call):
                        yield route, dep


def test_business_transactions_finish_before_send():
    seen = set()
    for route, dep in session_routes():
        seen.add(dep.call)
        assert dep.scope == "function", (route.methods, route.path, dep.call)
    assert {get_session, get_write_session} <= seen
