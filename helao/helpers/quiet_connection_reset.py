"""Silence the Windows Proactor traceback printed when a peer resets a socket.

When a browser closes a tab, the socket is reset. CPython's
``_ProactorBasePipeTransport._call_connection_lost`` then calls
``sock.shutdown()`` on the dead socket, which raises ``ConnectionResetError``
[WinError 10054] inside a loop callback nothing awaits, so asyncio's default
handler prints a full traceback for a connection that is already gone. Linux
never takes this path.

:func:`quiet_connection_reset` drops exactly that case and hands every other
context to the handler that was installed before it (or the default one).
"""

import asyncio

#: Raised by ``sock.shutdown()`` on a socket the peer reset or aborted.
_RESET_ERRORS = (ConnectionResetError, ConnectionAbortedError)
_CALLBACK = "_call_connection_lost"


def quiet_connection_reset(loop: asyncio.AbstractEventLoop) -> None:
    """Install on *loop* a handler that drops the close-on-reset noise."""
    previous = loop.get_exception_handler()

    def handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
        if isinstance(context.get("exception"), _RESET_ERRORS) and _CALLBACK in repr(
            context.get("handle")
        ):
            return
        if previous is None:
            loop.default_exception_handler(context)
        else:
            previous(loop, context)

    loop.set_exception_handler(handler)
