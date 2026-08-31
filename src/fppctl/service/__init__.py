"""The FastAPI service: FPP status, playback control, quick-switch config."""
from .config import Config
from .poller import Poller, Snapshot
from .server import build_adapter, create_app

__all__ = ["create_app", "build_adapter", "Config", "Poller", "Snapshot"]


def __getattr__(name):
    """`uvicorn fppctl.service:app` builds the app on demand.

    The module is server.py, not app.py: a submodule named `app` would be
    bound as a package attribute by the import above and shadow this
    __getattr__ entirely (module attributes win; __getattr__ is only the
    fallback). uvicorn would then get the module object and fail with
    "'module' object is not callable" at the first request.

    `uvicorn --factory fppctl.service:create_app` also works.
    """
    if name == "app":
        return create_app()
    raise AttributeError(name)
