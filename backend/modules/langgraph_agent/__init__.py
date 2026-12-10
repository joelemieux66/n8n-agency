"""LangGraph agent fleet module (error-triage, health-reporter, remediator, pipelines).

`router` is exposed lazily (PEP 562) on purpose: `langgraph dev` / Studio imports
`backend.modules.langgraph_agent.agent.studio`, which executes this package
__init__ on the way down. A direct `from .router import router` here would drag
the dashboard's websocket/database stack into the Studio process; the lazy
attribute keeps that import path clean while module auto-discovery
(getattr(mod, "router")) still works.
"""


def __getattr__(name: str):
    if name == "router":
        from .router import router as api_router

        # Importing the .router submodule binds `router` (the MODULE) onto this
        # package as a side effect, which would shadow this hook on the next
        # access. Overwrite the binding with the APIRouter so every access
        # after the first resolves to the right object.
        globals()["router"] = api_router
        return api_router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
