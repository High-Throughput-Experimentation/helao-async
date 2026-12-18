__all__ = ["makeBokehApp", "prewarm"]

from helao.ui.bokeh.operator import BokehOperator
from helao.ui.shared.operator.orch_backend import (
    RemoteBackend,
    import_operator_libraries,
)
from helao.ui.bokeh.vis import HelaoVis
from helao.helpers import helao_logging as logging
from helao.helpers.daemon_thread import run_in_daemon_thread
from helao.helpers.helao_dirs import helao_dirs

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER


def makeBokehApp(doc, confPrefix, server_key, helao_repo_root):
    """Build the standalone operator Bokeh document.

    Constructs a :class:`HelaoVis` host, a :class:`RemoteBackend` pointed at the
    orchestrator named by ``params.orch_key`` (or the lone group:orchestrator
    server), and a :class:`BokehOperator` UI bound to that backend.

    Args:
        doc: Bokeh document supplied by the Bokeh server for this session.
        confPrefix: Config prefix passed by ``bokeh_launcher.py``.
        server_key: Operator server key from the configuration.
        helao_repo_root: Absolute path to the HELAO repo root.

    Returns:
        Bokeh ``Document``: the same ``doc``, with the operator UI mounted.
    """
    app = HelaoVis(server_key=server_key, doc=doc)
    params = app.vis.server_cfg.get("params", {})
    backend = RemoteBackend(
        app.vis,
        orch_key=params.get("orch_key"),
        poll_interval=params.get("poll_interval", 5.0),
    )
    doc.operator = BokehOperator(app.vis, backend)
    return doc


async def prewarm(world_cfg: dict, server_key: str) -> None:
    """Import the experiment and sequence libraries in a worker thread.

    ``bokeh_launcher.py`` schedules this at startup. The document factory runs
    on the server loop, so without it the first page load would import every
    library there. ``import_autolibs`` caches per process, so the factory's own
    ``RemoteBackend`` then hits the cache. Never raises.
    """
    exc = await run_in_daemon_thread(
        lambda: import_operator_libraries(world_cfg, helao_dirs(world_cfg, server_key)),
        "operator-prewarm",
    )
    if exc is not None:
        LOGGER.error(
            "operator library pre-warm failed; first page load imports", exc_info=exc
        )
