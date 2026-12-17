"""Deployment registry for the helao hub proxy.

Runs under the JupyterHub env's python: stdlib and yaml only, no helao.* imports.
"""

import os
from typing import NamedTuple

import yaml

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class Target(NamedTuple):
    host: str
    port: int
    kind: str = (
        "orch"  # "ui" | "orch" | "bokeh": what the proxy rewrites (default: most restrictive)
    )


def _kind(key: str, srv: dict) -> str | None:
    """Proxy kind of one server, or None when remote users must not reach it.

    Remote users get the orchestrator (scheduled work), the Reflex UI and the Bokeh
    pages (operator, visualizers, control apps under the control lock). Action-server
    APIs and their Swagger pages skip the orchestrator's scheduling, so ``fast:``
    servers stay reachable only at the station.
    """
    if srv["host"] in _LOOPBACK:
        return None
    if key == "UI":
        return "ui"
    if srv.get("group") == "orchestrator":
        return "orch"
    if srv.get("bokeh"):
        return "bokeh"
    return None


def load_registry(path: str) -> dict[str, dict[str, Target]]:
    """Map deployment name to {SERVER: Target} for TLS configs: orchestrator, UI and Bokeh servers."""
    with open(path) as f:
        reg = yaml.safe_load(f)
    checkout = reg["checkout"]
    out = {}
    for name, cfg_path in reg["deployments"].items():
        full = cfg_path if os.path.isabs(cfg_path) else os.path.join(checkout, cfg_path)
        try:
            with open(full) as f:
                cfg = yaml.safe_load(f)
        except FileNotFoundError:
            raise FileNotFoundError(f"deployment {name!r}: config not found: {full}")
        if "tls" not in cfg:
            raise ValueError(
                f"{full}: no tls: block; the hub proxy serves TLS deployments only"
            )
        out[name] = {
            key: Target(srv["host"], int(srv["port"]), kind)
            for key, srv in cfg.get("servers", {}).items()
            if (kind := _kind(key, srv))
        }
    return out
