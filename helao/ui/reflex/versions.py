"""The /versions page: which code every server in this group loaded.

Fetches on mount and on Refresh only; there is no timer. Logic lives in
``helao/ui/shared/versions.py``. Spec:
docs/superpowers/specs/2026-12-17-versions-page-design.md and
docs/superpowers/specs/2026-12-17-repo-origin-check-design.md.
"""

from datetime import datetime

import reflex as rx

from helao.ui.shared import versions as V
from helao.ui.shared.palette import (
    GROUP_ERROR_TEXT_CLASS,
    REFLEX_WARNING_TEXT_CLASS,
    reflex_muted_text_class,
)

_CONFIG: dict = {"world_cfg": {}}
TIME_FMT = "YYYY-MM-DD HH:mm:ss"
NO_RECORD = "launch record not found (group started before this feature)"


def configure_versions(world_cfg: dict) -> None:
    """Bind the page to the loaded world config. Never raises."""
    _CONFIG["world_cfg"] = world_cfg if isinstance(world_cfg, dict) else {}


class VersionsState(rx.State):
    servers: list[list[str]] = []
    code: list[list[str]] = []
    repos: list[list[str]] = []
    remote: list[list[str]] = []
    prefix: str = ""
    launched_at: str = ""
    launch_hlo: str = ""
    note: str = ""
    fetched_at: str = ""
    busy: bool = False

    @rx.event(background=True)
    async def refresh(self, _tick: str = ""):
        async with self:
            if self.busy:
                return
            self.busy = True
        world = _CONFIG["world_cfg"]
        try:
            view = await V.collect(world)
        except BaseException:
            async with self:
                self.busy = False
            raise
        launch = view["launch"] or {}
        try:
            async with self:
                self.servers = V.server_rows(view)
                self.code = V.code_rows(view)
                self.repos = V.repo_rows(view)
                self.remote = V.remote_rows(view)
                self.prefix = V.config_prefix(world)
                self.launched_at = launch.get("launched_at") or ""
                self.launch_hlo = launch.get("hlo_version") or ""
                self.note = "" if view["launch"] else NO_RECORD
                self.fetched_at = datetime.now().astimezone().isoformat()
                self.busy = False
        except BaseException:
            async with self:
                self.busy = False
            raise


def _when(value) -> rx.Component:
    """An ISO time in the browser's local timezone, or n/a."""
    return rx.cond(
        value != "",
        rx.moment(value, format=TIME_FMT, local=True),
        rx.text("n/a"),
    )


def _table(headers: tuple, rows, cell) -> rx.Component:
    return rx.table.root(
        rx.table.header(
            rx.table.row(*(rx.table.column_header_cell(h) for h in headers))
        ),
        rx.table.body(rx.foreach(rows, cell)),
    )


def _flag(value, cls: str) -> rx.Component:
    """The flag text ("drift"/"modified"), coloured only when set."""
    return rx.cond(value != "", rx.text(value, class_name=cls), "")


def _status(text, warn) -> rx.Component:
    """Upstream status, amber when it needs action."""
    return rx.cond(
        warn != "",
        rx.text(text, class_name=REFLEX_WARNING_TEXT_CLASS),
        rx.text(text),
    )


def _as_of(value, stale) -> rx.Component:
    """Last fetch time, amber when the fetch thread is overdue."""
    return rx.cond(
        stale != "",
        rx.box(_when(value), class_name=REFLEX_WARNING_TEXT_CLASS),
        _when(value),
    )


def _repo_row(r: list[str]) -> rx.Component:
    # repo, HEAD, date, dirty, branch, upstream, status, as of, warn, stale
    return rx.table.row(
        rx.table.cell(r[0]),
        rx.table.cell(r[1]),
        rx.table.cell(_when(r[2])),
        rx.table.cell(r[3]),
        rx.table.cell(r[4]),
        rx.table.cell(r[5]),
        rx.table.cell(_status(r[6], r[8])),
        rx.table.cell(_as_of(r[7], r[9])),
    )


def _remote_row(r: list[str]) -> rx.Component:
    # host, repo, branch, upstream, status, as of, warn, stale
    return rx.table.row(
        rx.table.cell(r[0]),
        rx.table.cell(r[1]),
        rx.table.cell(r[2]),
        rx.table.cell(_status(r[4], r[6])),
        rx.table.cell(_as_of(r[5], r[7])),
    )


def _server_row(r: list[str]) -> rx.Component:
    return rx.table.row(
        *(rx.table.cell(r[i]) for i in range(4)),
        rx.table.cell(
            rx.cond(r[5] != "", rx.text(r[4], class_name=GROUP_ERROR_TEXT_CLASS), r[4])
        ),
        rx.table.cell(_flag(r[5], GROUP_ERROR_TEXT_CLASS)),
        rx.table.cell(_when(r[6])),
    )


def _code_row(r: list[str]) -> rx.Component:
    return rx.table.row(
        *(rx.table.cell(r[i]) for i in range(5)),
        rx.table.cell(_when(r[5])),
        rx.table.cell(_flag(r[6], REFLEX_WARNING_TEXT_CLASS)),
    )


def versions_page() -> rx.Component:
    return rx.vstack(
        rx.hstack(
            rx.button(
                "Refresh",
                on_click=VersionsState.refresh(""),
                loading=VersionsState.busy,
            ),
            rx.text("fetched ", class_name=reflex_muted_text_class()),
            _when(VersionsState.fetched_at),
            align="center",
        ),
        rx.heading("Launch", size="4"),
        rx.text(VersionsState.note, weight="bold"),
        rx.hstack(
            rx.text("config ", VersionsState.prefix),
            rx.text("launched "),
            _when(VersionsState.launched_at),
            rx.text("hlo_version ", VersionsState.launch_hlo),
            spacing="3",
        ),
        _table(
            ("repo", "HEAD", "date", "dirty", "branch", "upstream", "status", "as of"),
            VersionsState.repos,
            _repo_row,
        ),
        rx.cond(
            VersionsState.remote.length() > 0,
            rx.vstack(
                rx.heading("Remote hosts", size="4"),
                _table(
                    ("host", "repo", "branch", "status", "as of"),
                    VersionsState.remote,
                    _remote_row,
                ),
            ),
        ),
        rx.heading("Servers", size="4"),
        _table(
            ("server", "host:port", "group", "status", "hlo_version", "", "started"),
            VersionsState.servers,
            _server_row,
        ),
        rx.heading("Code", size="4"),
        _table(
            ("server", "kind", "name", "path", "commit", "date", ""),
            VersionsState.code,
            _code_row,
        ),
        on_mount=VersionsState.refresh(""),
        padding="1em",
        spacing="3",
    )
