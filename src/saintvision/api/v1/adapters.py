"""Agent adapter status: what is installed, signed in, and drivable.

Read-only. Nothing here installs a tool, signs anyone in, or starts a session,
and that is a deliberate boundary rather than an unfinished one: a Run has no
human in front of it, so a login flow would block until it timed out, and
fetching software during a request is a change to somebody's workstation that
nobody reviewed.

The screens Gemini builds poll this. Three consequences shaped it:

**One call per tool, not three.** "Is it installed", "which version" and "is it
signed in" are always asked together, and answering them separately means three
subprocess launches per tool per refresh.

**A tool that cannot answer says ``unknown``.** The tempting alternative is to
send a trivial prompt and infer login from whether it errors — which bills the
user every time a status screen refreshes.

**Installed-but-not-on-PATH is its own answer.** It looks identical to "not
installed" to anything that only checks ``which``, and it needs the opposite
advice.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from ...adapters import agents
from ...identity.principal import Principal
from .. import schemas
from ..deps import get_principal
from ..problem import RES_NOT_FOUND, CanonicalProblem

router = APIRouter(prefix="/v1", tags=["adapters"])


def _public_status(row):
    result = {key: value for key, value in row.items() if key not in ("path","installedElsewhere")}
    if row.get("installedElsewhere"):
        result["instructions"] = "Installed outside PATH. Ask the server operator to configure PATH."
    return result


@router.get("/adapters")
def list_adapters(principal: Principal = Depends(get_principal)) -> dict:
    """Install and login state for every agent CLI this platform knows about.

    Ordered, so a status screen does not reshuffle between refreshes. One tool
    failing is reported as that tool's state rather than failing the request —
    a screen showing three answers and a problem beats a screen showing nothing.
    """
    rows = [_public_status(row) for row in agents.readiness()]
    return {
        "adapters": rows,
        "measurementScope": "control-plane-host",
        "remoteNodeReadiness": "unknown",
        "readyCount": sum(
            1
            for row in rows
            if row.get("installed")
            and row.get("headless")
            and row.get("loginState") == "logged_in"
        ),
        # Said once, here, rather than implied by the absence of a button.
        "note": (
            "Status is observed, never changed. Installing a tool and signing "
            "in are things a person does on the machine; the platform reports "
            "what it finds."
        ),
    }


@router.get("/adapters/{name}", response_model=schemas.AdapterReadinessResponse, response_model_exclude={"path","installed_elsewhere"})
def read_adapter(name: str, principal: Principal = Depends(get_principal)) -> dict:
    """One tool's state, or the canonical refusal.

    The 404 is the canonical ``ProblemDetails`` (``RES-0004``), the same body
    ``model_release`` and the lineage reads give. #180 pinned the old
    ``HTTPException`` shape -- ``{"detail": "unknown adapter: ..."}``, with no
    ``code`` and no ``type`` -- deliberately, as a record of what was served; this
    replaces it, and that test is updated in the same commit rather than deleted.

    **The name is not echoed.** The old detail repeated whatever the caller put in
    the path, which puts caller-controlled text in a body a screen renders. The
    canonical detail is fixed, and the name is in the request the caller already
    has.
    """
    try:
        adapter = agents.adapter_for(name)
    except KeyError:
        raise CanonicalProblem(RES_NOT_FOUND, 404, "No such adapter.") from None
    probe = adapter.probe()
    return {
        **_public_status(adapter.readiness()),
        "reachable": probe.reachable,
        "latencyMs": probe.latency_ms,
    }
