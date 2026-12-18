"""Tests for the plate-photo mixin and its controls, without a running app."""

import asyncio
import threading

import numpy as np
import pytest
import reflex as rx

from helao.core.tests._plate_photo_fakes import (
    EXTENT,
    FakeLoader,
    FakePhotoState,
    FakePlateAPI,
    bound_events,
    note,
    png_bytes,
    serving,
    top_row_red,
)
from helao.ui.reflex import plate_photo as rpp
from helao.ui.reflex import plots
from helao.ui.shared import plate_photo


@pytest.fixture(autouse=True)
def _fresh_cache():
    plate_photo._IMAGES.clear()
    yield
    plate_photo._IMAGES.clear()


def _with_api(monkeypatch, api):
    monkeypatch.setattr(rpp, "_plate_api", lambda: api)
    return api


def test_load_photos_fills_the_options_off_first_and_resets_the_choice(monkeypatch):
    _with_api(
        monkeypatch,
        FakePlateAPI(
            [note(variant="raw"), note(variant="stretched")],
        ),
    )
    state = FakePhotoState()
    state.photo_choice = "a photo of the previous plate"
    state._load_photos(10197)
    assert state.photo_options == [
        "off",
        "postanneal stretched (102250_x_postanneal.png)",
        "postanneal raw (102250_x_postanneal.png)",
    ]
    assert state.photo_choice == "off"
    assert state.photo_note == ""
    assert len(state._photos) == 2


@pytest.mark.parametrize(
    "api, expected",
    [
        (None, "no plate API is configured"),
        (FakePlateAPI([note()], loader=None), "HELAO_CREDENTIALS"),
        (FakePlateAPI([]), rpp.NO_PHOTOS_NOTE),
        (FakePlateAPI(error=RuntimeError("HTTP 503")), "HTTP 503"),
    ],
    ids=["no-api", "no-credentials", "no-notes", "lookup-raises"],
)
def test_load_photos_offers_only_off_and_says_why(monkeypatch, api, expected):
    """A stale plate's photos must not survive, and a lookup error must not
    escape: ``retrieve`` calls this and has to finish."""
    _with_api(monkeypatch, api)
    state = FakePhotoState()
    state.photo_options = ["off", "a photo of the previous plate"]
    state._photos = ["stale"]
    state._load_photos(10197)
    assert state.photo_options == ["off"]
    assert state.photo_choice == "off"
    assert state._photos == []
    assert expected in state.photo_note


def test_no_credentials_never_calls_the_plate_api(monkeypatch):
    api = _with_api(monkeypatch, FakePlateAPI([note()], loader=None))
    FakePhotoState()._load_photos(10197)
    assert api.lookups == []


def test_underlay_arg_is_none_with_the_photo_off(monkeypatch):
    api = _with_api(monkeypatch, serving(top_row_red()))
    state = FakePhotoState()
    state._load_photos(10197)
    assert state._underlay_arg() is None
    assert api.loader.calls == []


def test_underlay_arg_returns_the_chosen_photo_and_its_extent(monkeypatch):
    _with_api(monkeypatch, serving(top_row_red(rows=8, cols=6)))
    state = FakePhotoState()
    state._load_photos(10197)
    asyncio.run(state.set_photo_choice(state.photo_options[1]))
    rgba, extent = state._underlay_arg()
    assert rgba.shape == (8, 6, 4)
    assert np.array_equal(rgba, top_row_red(rows=8, cols=6))
    assert extent == EXTENT


def test_underlay_arg_follows_the_choice_among_several_photos(monkeypatch):
    """Two photos, different images and extents: the choice picks, not order."""
    extent_b = ((-20.0, 20.0), (0.0, 40.0))
    img = {"a.png": top_row_red(rows=8, cols=6), "b.png": top_row_red(rows=4, cols=3)}
    img["b.png"][1, 1] = (0, 255, 0, 255)  # a pixel only photo b has
    ext = {"a.png": EXTENT, "b.png": extent_b}
    notes = [note(input_png=n, extent=ext[n]) for n in img]
    blobs = {e["image_s3_uri"]: png_bytes(img[n]) for e, n in zip(notes, img)}
    _with_api(monkeypatch, FakePlateAPI(notes, loader=FakeLoader(blobs)))
    state = FakePhotoState()
    state._load_photos(10197)
    assert len(state.photo_options) == 3
    for option in (state.photo_options[2], state.photo_options[1]):
        name = "a.png" if "a.png" in option else "b.png"
        asyncio.run(state.set_photo_choice(option))
        rgba, extent = state._underlay_arg()
        assert np.array_equal(rgba, img[name])
        assert extent == ext[name]


def test_a_failed_image_fetch_draws_without_a_photo_and_names_it(monkeypatch):
    api = serving(top_row_red())
    api.loader = FakeLoader(error=OSError("access denied"))
    _with_api(monkeypatch, api)
    state = FakePhotoState()
    state._load_photos(10197)
    label = state.photo_options[1]
    asyncio.run(state.set_photo_choice(label))
    assert state._underlay_arg() is None
    assert label in state.photo_note and "access denied" in state.photo_note


def test_a_successful_read_clears_a_previous_read_error(monkeypatch):
    api = serving(top_row_red())
    good = api.loader
    api.loader = FakeLoader(error=OSError("access denied"))
    _with_api(monkeypatch, api)
    state = FakePhotoState()
    state._load_photos(10197)
    asyncio.run(state.set_photo_choice(state.photo_options[1]))
    assert state._underlay_arg() is None
    assert "access denied" in state.photo_note
    api.loader = good
    asyncio.run(
        state.set_photo_choice(state.photo_options[1])
    )  # choosing again refetches
    assert state._underlay_arg() is not None
    assert state.photo_note == ""


def test_choosing_a_photo_or_off_redraws_and_an_unknown_choice_is_off(monkeypatch):
    _with_api(monkeypatch, serving(top_row_red()))
    state = FakePhotoState()
    state._load_photos(10197)
    label = state.photo_options[1]
    asyncio.run(state.set_photo_choice(label))
    assert (state.photo_choice, state.redraws) == (label, 1)
    asyncio.run(state.set_photo_choice("off"))
    assert (state.photo_choice, state.redraws) == ("off", 2)
    asyncio.run(state.set_photo_choice("not an option"))
    assert state.photo_choice == "off"


def test_opacity_is_clamped_and_redraws_only_with_a_photo_shown(monkeypatch):
    _with_api(monkeypatch, serving(top_row_red()))
    state = FakePhotoState()
    state._load_photos(10197)
    asyncio.run(state.set_photo_opacity([0.3]))
    assert (state.photo_opacity, state.redraws) == (0.3, 0)
    asyncio.run(state.set_photo_choice(state.photo_options[1]))
    asyncio.run(state.set_photo_opacity([1.7]))
    assert (state.photo_opacity, state.redraws) == (1.0, 2)
    asyncio.run(state.set_photo_opacity([-1.0]))
    assert state.photo_opacity == 0.0


def test_photo_controls_bind_the_select_and_the_slider_at_render():
    """Event-binding errors appear at render, not at import."""

    class PhotoControlsProbeState(rpp.PlatePhotoState, rx.State):
        def _redraw_photo(self) -> None:
            pass

    bound = bound_events(rpp.photo_controls(PhotoControlsProbeState))
    assert ("SelectRoot", "on_change", "set_photo_choice") in bound
    assert ("Slider", "on_value_commit", "set_photo_opacity") in bound


def test_choosing_a_photo_fetches_it_off_the_event_loop(monkeypatch):
    """Off-loop IO spec 9: the S3 GET and PIL decode ran on the loop."""
    api = _with_api(monkeypatch, serving(top_row_red()))
    seen = []
    real = api.loader.get_bytes

    def recording(bucket, key):
        seen.append(threading.get_ident())
        return real(bucket, key)

    api.loader.get_bytes = recording
    state = FakePhotoState()
    state._load_photos(10197)

    async def run():
        await state.set_photo_choice(state.photo_options[1])
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert seen and loop_thread not in seen, "photo fetched on the event loop"
    assert state._underlay_arg() is not None and state.redraws == 1


def test_underlay_arg_never_fetches(monkeypatch):
    """It runs inside a draw on the loop: a photo not yet fetched is skipped."""
    api = _with_api(monkeypatch, serving(top_row_red()))
    state = FakePhotoState()
    state._load_photos(10197)
    state.photo_choice = state.photo_options[1]  # chosen, never fetched
    assert state._underlay_arg() is None
    assert api.loader.calls == []
    assert "off and back on" in state.photo_note
