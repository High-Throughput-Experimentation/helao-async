"""quiet_connection_reset drops only the Windows Proactor close-on-reset noise."""

import asyncio

from helao.helpers.quiet_connection_reset import quiet_connection_reset


class _Handle:
    """Stands in for the asyncio Handle whose repr names the callback."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return f"<Handle {self.name}()>"


def _run(contexts):
    """Install on a fresh loop over a recording handler; return what got through."""
    seen = []
    loop = asyncio.new_event_loop()
    try:
        loop.set_exception_handler(lambda _loop, ctx: seen.append(ctx))
        quiet_connection_reset(loop)
        for ctx in contexts:
            loop.call_exception_handler(ctx)
    finally:
        loop.close()
    return seen


def test_a_reset_while_closing_a_proactor_transport_is_dropped() -> None:
    noise = {
        "message": "Exception in callback",
        "exception": ConnectionResetError(10054, "forcibly closed"),
        "handle": _Handle("_ProactorBasePipeTransport._call_connection_lost"),
    }
    assert _run([noise]) == []


def test_anything_else_reaches_the_previous_handler() -> None:
    other_callback = {
        "message": "Exception in callback",
        "exception": ConnectionResetError(10054, "forcibly closed"),
        "handle": _Handle("Something._read_ready"),
    }
    other_error = {
        "message": "Exception in callback",
        "exception": ValueError("real bug"),
        "handle": _Handle("_ProactorBasePipeTransport._call_connection_lost"),
    }
    no_exception = {"message": "Task was destroyed but it is pending!"}
    assert _run([other_callback, other_error, no_exception]) == [
        other_callback,
        other_error,
        no_exception,
    ]


def test_with_no_previous_handler_the_default_one_is_used(caplog) -> None:
    loop = asyncio.new_event_loop()
    try:
        quiet_connection_reset(loop)
        loop.call_exception_handler(
            {"message": "boom", "exception": ValueError("real bug")}
        )
    finally:
        loop.close()
    assert "boom" in caplog.text


def test_the_reflex_frontend_installs_it_at_startup(tmp_path) -> None:
    """The frontend's lifespan puts the handler on the loop that serves it."""
    import reflex_launcher as rl

    app = rl.frontend_app(str(tmp_path), "http://127.0.0.1:1", False)
    sent = []

    async def run():
        loop = asyncio.get_running_loop()
        before = loop.get_exception_handler()
        messages = iter([{"type": "lifespan.startup"}])

        async def receive():
            try:
                return next(messages)
            except StopIteration:
                await asyncio.sleep(3600)

        async def send(message):
            sent.append(message["type"])

        task = asyncio.create_task(app({"type": "lifespan"}, receive, send))
        while not sent:
            await asyncio.sleep(0.01)
        task.cancel()
        return before, loop.get_exception_handler()

    before, after = asyncio.run(run())
    assert sent[0] == "lifespan.startup.complete"
    assert before is None and after is not None
