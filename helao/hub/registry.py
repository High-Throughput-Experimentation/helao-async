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


def load_registry(path: str) -> dict[str, dict[str, Target]]:
    """Map deployment name to {SERVER: Target} for TLS configs, skipping loopback servers."""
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
            raise ValueError(f"{full}: no tls: block; the hub proxy serves TLS deployments only")
        out[name] = {
            key: Target(srv["host"], int(srv["port"]))
            for key, srv in cfg.get("servers", {}).items()
            if srv["host"] not in _LOOPBACK
        }
    return out
