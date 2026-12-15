"""Notebook-side client for helao stations behind the JupyterHub proxy."""

import os

import httpx

from helao.core.error import ErrorCodes
from helao.helpers import helao_logging as logging
from helao.helpers.dispatcher import _query_safe

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER


def hub_settings() -> tuple[str, str] | None:
    """Return ``(base_url, token)`` from the environment, or None if no proxy is set."""
    base = os.environ.get("HELAO_HUB_PROXY")
    if not base:
        return None
    token = os.environ.get("JUPYTERHUB_API_TOKEN")
    if not token:
        raise RuntimeError("HELAO_HUB_PROXY is set but JUPYTERHUB_API_TOKEN is missing")
    return base, token


def hub_dispatcher(
    base_url: str,
    token: str,
    deployment: str,
    server_key: str,
    action: str,
    params_dict: dict = {},
    json_dict: dict = {},
    timeout: int = 180,
) -> tuple:
    """POST an action through the hub proxy; mirrors ``private_dispatcher``'s HTTP path.

    Returns ``(response, error_code)``. System CAs verify the hub cert; no client cert.
    """
    url = f"{base_url.rstrip('/')}/{deployment}/{server_key}/{action}"
    with httpx.Client(
        timeout=httpx.Timeout(timeout), trust_env=False, verify=True
    ) as client:
        resp = client.post(
            url,
            params=_query_safe(params_dict),
            json=json_dict,
            headers={"Authorization": f"token {token}"},
        )
    error_code = ErrorCodes.http
    try:
        response = resp.json()
        if resp.status_code == 200:
            error_code = ErrorCodes.none
        else:
            LOGGER.error(
                f"{server_key}/{action} POST request returned status {resp.status_code}: '{response}')"
            )
    except Exception:
        LOGGER.error(
            f"{server_key}/{action} hub_dispatcher could not decode response: '{resp}')",
            exc_info=True,
        )
        response = None
    return response, error_code
