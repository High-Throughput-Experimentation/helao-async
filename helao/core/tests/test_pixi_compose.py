from pathlib import Path

import pytest

import pixi_compose as pc

BASE = {
    "workspace": {
        "name": "helao",
        "channels": ["conda-forge"],
        "platforms": ["linux-64", "win-64"],
    },
    "dependencies": {"python": "3.14.*", "numpy": "*", "paramiko": "3.*"},
    "target": {
        "win-64": {
            "dependencies": {"comtypes": "*"},
            "activation": {"env": {"PYTHONPATH": "%PIXI_PROJECT_ROOT%"}},
        },
        "linux-64": {"activation": {"env": {"PYTHONPATH": "$PIXI_PROJECT_ROOT"}}},
    },
    "pypi-dependencies": {"uuid7": "*"},
}


def _folder(root: Path, name: str, **files: str) -> Path:
    f = root / name
    f.mkdir(parents=True)
    for fname, text in files.items():
        (f / fname.replace("__", ".")).write_bytes(text.encode("utf-8"))
    return f


@pytest.mark.parametrize(
    "line, want",
    [
        ("pyserial", ("pyserial", "*")),
        ("bokeh=3", ("bokeh", "3.*")),
        ("python=3.14", ("python", "3.14.*")),
        ("nodejs>=22.12", ("nodejs", ">=22.12")),
        ("setuptools<82", ("setuptools", "<82")),
        ("conda-forge::jupyterlab", ("jupyterlab", "*")),
        ("pytorch=*=cuda129*", ("pytorch", {"version": "*", "build": "cuda129*"})),
        ("x=1.2=py_0", ("x", {"version": "1.2.*", "build": "py_0"})),
    ],
)
def test_conda_spec(line, want):
    assert pc.conda_spec(line) == want


@pytest.mark.parametrize(
    "line, want",
    [
        ("nidaqmx", ("nidaqmx", "*", None)),
        ("xy[reflex]", ("xy", {"version": "*", "extras": ["reflex"]}, None)),
        ("x==1.0", ("x", "==1.0", None)),
        (
            'comtypes; sys_platform == "win32"',
            ("comtypes", "*", 'sys_platform == "win32"'),
        ),
        (
            "https://github.com/meerstetter/pyMeCom/archive/master.zip",
            (
                "mecom",
                {"url": "https://github.com/meerstetter/pyMeCom/archive/master.zip"},
                None,
            ),
        ),
        (
            "GSAS-II[useful] @ git+https://github.com/AdvancedPhotonSource/GSAS-II.git",
            (
                "GSAS-II",
                {
                    "git": "https://github.com/AdvancedPhotonSource/GSAS-II.git",
                    "extras": ["useful"],
                },
                None,
            ),
        ),
    ],
)
def test_pypi_spec(line, want):
    assert pc.pypi_spec(line) == want


def test_pypi_spec_ignores_comments_blank_and_crlf(tmp_path):
    f = _folder(
        tmp_path,
        "a",
        requirements__txt="# hdr\r\n\r\nfabio  # tiff io\r\nzaber-motion\r\n",
    )
    m = pc.compose(BASE, {f}, "linux-64", tmp_path)
    assert m["pypi-dependencies"] == {"uuid7": "*", "fabio": "*", "zaber-motion": "*"}


def test_unmapped_url_requirement_is_an_error():
    with pytest.raises(pc.ComposeError, match="URL_DIST_NAMES"):
        pc.pypi_spec("https://example.com/foo/bar/archive/master.zip")


def test_requirements_option_line_is_an_error():
    with pytest.raises(pc.ComposeError, match="not supported"):
        pc.pypi_spec("-r other.txt")


def test_compose_folds_host_target_and_keeps_host_platform_only(tmp_path):
    m = pc.compose(BASE, set(), "win-64", tmp_path)
    assert m["workspace"]["platforms"] == ["win-64"]
    assert "target" not in m
    assert m["dependencies"]["comtypes"] == "*"
    m = pc.compose(BASE, set(), "linux-64", tmp_path)
    assert "comtypes" not in m["dependencies"]


def test_compose_sets_absolute_activation(tmp_path):
    states = [tmp_path / "r1/STATES/s.json", tmp_path / "r2/STATES/s.json"]
    m = pc.compose(BASE, set(), "linux-64", tmp_path, states)
    env = m["activation"]["env"]
    assert env["PYTHONPATH"] == str(tmp_path)
    assert env["HELAOLAUNCH"] == str(tmp_path / "helao.sh")
    assert env["HELAO_STATION_PREFIXES"] == ":".join(sorted(map(str, states)))
    w = pc.compose(BASE, set(), "win-64", tmp_path, states)["activation"]["env"]
    assert w["HELAOLAUNCH"] == str(tmp_path / "helao.bat")
    assert w["HELAO_STATION_PREFIXES"] == ";".join(sorted(map(str, states)))


def test_compose_reads_root_env_files_for_the_host_platform_only(tmp_path):
    f = _folder(
        tmp_path,
        "srv",
        environment__yml="dependencies: [minimalmodbus, {pip: [pyft232]}]\n",
        **{
            "environment_linux-64__yml": "dependencies: [gfortran]\n",
            "environment_win-64__yml": "dependencies: [m2w64-gcc]\n",
        },
    )
    sub = f / "sidecar"
    sub.mkdir()
    (sub / "environment.yml").write_text("dependencies: [python=3.9]\n", "utf-8")
    (f / "environment-sim.yml").write_text("dependencies: [python=3.9]\n", "utf-8")
    m = pc.compose(BASE, {f}, "linux-64", tmp_path)
    assert {"minimalmodbus", "gfortran"} <= set(m["dependencies"])
    assert "m2w64-gcc" not in m["dependencies"]
    assert m["dependencies"]["python"] == "3.14.*"  # sidecar/sim ymls never read
    assert m["pypi-dependencies"]["pyft232"] == "*"


def test_win32_marker_selects_by_platform(tmp_path):
    f = _folder(
        tmp_path,
        "g",
        requirements__txt="comtypes; sys_platform == \"win32\"\nposixonly; sys_platform != 'win32'\n",
    )
    lin = pc.compose(BASE, {f}, "linux-64", tmp_path)["pypi-dependencies"]
    win = pc.compose(BASE, {f}, "win-64", tmp_path)["pypi-dependencies"]
    assert "comtypes" not in lin and "posixonly" in lin
    assert "comtypes" in win and "posixonly" not in win


def test_unsupported_marker_is_an_error(tmp_path):
    f = _folder(tmp_path, "g", requirements__txt='x; python_version < "3.10"\n')
    with pytest.raises(pc.ComposeError, match="marker"):
        pc.compose(BASE, {f}, "linux-64", tmp_path)


def test_two_folders_disagreeing_on_a_spec_is_an_error(tmp_path):
    a = _folder(tmp_path, "a", environment__yml="dependencies: [pyvisa=1.13]\n")
    b = _folder(tmp_path, "b", environment__yml="dependencies: [pyvisa=1.14]\n")
    with pytest.raises(pc.ComposeError, match="pyvisa"):
        pc.compose(BASE, {a, b}, "linux-64", tmp_path)


def test_identical_specs_from_two_folders_dedupe(tmp_path):
    a = _folder(tmp_path, "a", environment__yml="dependencies: [pyserial]\n")
    b = _folder(tmp_path, "b", environment__yml="dependencies: [pyserial]\n")
    assert (
        pc.compose(BASE, {a, b}, "linux-64", tmp_path)["dependencies"]["pyserial"]
        == "*"
    )


def test_folder_overriding_a_base_spec_warns(tmp_path):
    f = _folder(tmp_path, "a", environment__yml="dependencies: [numpy=2.2]\n")
    said = []
    m = pc.compose(BASE, {f}, "linux-64", tmp_path, warn=said.append)
    assert m["dependencies"]["numpy"] == "2.2.*"
    assert len(said) == 1 and "numpy" in said[0]
    same = _folder(tmp_path, "b", environment__yml="dependencies: [paramiko=3]\n")
    said.clear()
    pc.compose(BASE, {same}, "linux-64", tmp_path, warn=said.append)
    assert said == []  # same spec as base: no warning


def test_cuda_pytorch_overrides_pytorch_cpu(tmp_path):
    cpu = _folder(
        tmp_path, "sim", environment__yml="dependencies: [pytorch-cpu, gpytorch]\n"
    )
    gpu = _folder(
        tmp_path,
        "gpu",
        **{"environment_linux-64__yml": "dependencies: [pytorch=*=cuda129*]\n"},
    )
    both = pc.compose(BASE, {cpu, gpu}, "linux-64", tmp_path)["dependencies"]
    assert "pytorch-cpu" not in both and "gpytorch" in both
    only_cpu = pc.compose(BASE, {cpu}, "linux-64", tmp_path)["dependencies"]
    assert "pytorch-cpu" in only_cpu


def test_cuda_platform_entry_is_named_and_keyed(tmp_path):
    gpu = _folder(
        tmp_path,
        "gpu",
        **{"environment_linux-64__yml": "dependencies: [pytorch=*=cuda129*]\n"},
    )
    m = pc.compose(BASE, {gpu}, "linux-64", tmp_path)
    assert m["workspace"]["platforms"] == [
        {"name": "linux-64-cuda", "platform": "linux-64", "cuda": "12.9"}
    ]
    assert pc.platform_key(m) == "linux-64-cuda"
    assert pc.platform_key(pc.compose(BASE, set(), "linux-64", tmp_path)) == "linux-64"


def test_host_without_cuda_drops_cuda_builds_and_warns(tmp_path):
    # a CPU host (sage) running a config whose folder pins CUDA torch
    cpu = _folder(tmp_path, "sim", environment__yml="dependencies: [pytorch-cpu]\n")
    gpu = _folder(
        tmp_path,
        "gpu",
        **{
            "environment_linux-64__yml": "dependencies: [pytorch=2.12=cuda129*, torchvision=*=cuda129*]\n"
        },
    )
    said = []
    m = pc.compose(BASE, {cpu, gpu}, "linux-64", tmp_path, warn=said.append, cuda=False)
    assert m["workspace"]["platforms"] == ["linux-64"]
    deps = m["dependencies"]
    assert deps["pytorch"] == "2.12.*" and deps["torchvision"] == "*"
    assert "pytorch-cpu" in deps  # CPU torch wins on a CPU host
    assert any("pytorch" in s and "no CUDA" in s for s in said)


def test_cuda_token_inside_a_build_string(tmp_path):
    gpu = _folder(
        tmp_path,
        "gpu",
        **{
            "environment_linux-64__yml": "dependencies: [pytorch=*=py314_cuda129*, foo=*=nocuda129]\n"
        },
    )
    m = pc.compose(BASE, {gpu}, "linux-64", tmp_path)
    assert pc.platform_key(m) == "linux-64-cuda"
    assert m["workspace"]["platforms"][0]["cuda"] == "12.9"
    said = []
    m = pc.compose(BASE, {gpu}, "linux-64", tmp_path, warn=said.append, cuda=False)
    assert m["dependencies"]["pytorch"] == "*"
    assert m["dependencies"]["foo"] == {"version": "*", "build": "nocuda129"}
    assert pc.platform_key(m) == "linux-64"
    assert len([s for s in said if "pytorch" in s and "no CUDA" in s]) == 1


def test_cpu_host_agrees_a_cuda_pin_with_a_plain_pin(tmp_path):
    plain = _folder(tmp_path, "a", environment__yml="dependencies: [pytorch]\n")
    gpu = _folder(
        tmp_path, "b", environment__yml="dependencies: [pytorch=*=cuda129*]\n"
    )
    said = []
    m = pc.compose(
        BASE, {plain, gpu}, "linux-64", tmp_path, warn=said.append, cuda=False
    )
    assert m["dependencies"]["pytorch"] == "*"
    assert len([s for s in said if "pytorch" in s and "no CUDA" in s]) == 1
    with pytest.raises(pc.ComposeError, match="pytorch"):  # a GPU host still conflicts
        pc.compose(BASE, {plain, gpu}, "linux-64", tmp_path)


def test_cuda_platform_entry_uses_subdir_for_a_new_pixi(tmp_path):
    # pixi >= 0.86 deprecates `platform` in the entry; pixi 0.84 rejects `subdir`
    gpu = _folder(
        tmp_path,
        "gpu",
        **{"environment_linux-64__yml": "dependencies: [pytorch=*=cuda129*]\n"},
    )
    m = pc.compose(BASE, {gpu}, "linux-64", tmp_path, subdir=True)
    assert m["workspace"]["platforms"] == [
        {"name": "linux-64-cuda", "subdir": "linux-64", "cuda": "12.9"}
    ]
    assert pc.platform_key(m) == "linux-64-cuda"


def test_two_cuda_versions_is_an_error(tmp_path):
    a = _folder(tmp_path, "a", environment__yml="dependencies: [pytorch=*=cuda129*]\n")
    b = _folder(
        tmp_path, "b", environment__yml="dependencies: [torchvision=*=cuda118*]\n"
    )
    with pytest.raises(pc.ComposeError, match="CUDA"):
        pc.compose(BASE, {a, b}, "linux-64", tmp_path)


def test_pip_env_becomes_activation_with_shell_syntax(tmp_path):
    f = _folder(tmp_path, "a", requirements__txt="x\n")
    over = {f: {"PKG_CONFIG_LIBDIR": "{prefix}/lib/pkgconfig", "FC_LD": ""}}
    lin = pc.compose(BASE, {f}, "linux-64", tmp_path, pip_env_for=over.get)
    assert (
        lin["activation"]["env"]["PKG_CONFIG_LIBDIR"] == "$CONDA_PREFIX/lib/pkgconfig"
    )
    assert lin["activation"]["env"]["FC_LD"] == ""
    over = {f: {"PATH": "{prefix}\\Library\\bin;{PATH}"}}
    win = pc.compose(BASE, {f}, "win-64", tmp_path, pip_env_for=over.get)
    assert win["activation"]["env"]["PATH"] == "%CONDA_PREFIX%\\Library\\bin;%PATH%"


def test_two_folders_setting_one_variable_differently_is_an_error(tmp_path):
    a = _folder(tmp_path, "a", requirements__txt="x\n")
    b = _folder(tmp_path, "b", requirements__txt="y\n")
    over = {a: {"CC": "gcc"}, b: {"CC": "clang"}}
    with pytest.raises(pc.ComposeError, match="CC"):
        pc.compose(BASE, {a, b}, "linux-64", tmp_path, pip_env_for=over.get)


def test_compose_does_not_mutate_base(tmp_path):
    import copy

    before = copy.deepcopy(BASE)
    f = _folder(tmp_path, "a", environment__yml="dependencies: [pyserial]\n")
    pc.compose(BASE, {f}, "win-64", tmp_path)
    assert BASE == before


import hashlib

CH = "https://conda.anaconda.org/conda-forge/linux-64"


def _lock(path: Path, numpy: str, extra: str = "") -> Path:
    path.write_text(
        f"""version: 7
platforms:
- name: linux-64
  virtual-packages: [__unix=0, __linux=4.18]
- name: linux-64-cuda
  subdir: linux-64
  virtual-packages: [__cuda=12.9, __unix=0, __linux=4.18]
environments:
  default:
    channels:
    - url: https://conda.anaconda.org/conda-forge/
    packages:
      linux-64:
      - conda: {CH}/numpy-{numpy}-py314h1_0.conda
      - pypi: https://files.example/uuid7-0.1.0-py3-none-any.whl
      linux-64-cuda:
      - conda: {CH}/numpy-{numpy}-py314h1_0.conda
      - conda: https://conda.anaconda.org/conda-forge/noarch/cuda-version-12.9-h1_3.conda
      - pypi: https://files.example/uuid7-0.1.0-py3-none-any.whl
{extra}packages:
- conda: {CH}/numpy-{numpy}-py314h1_0.conda
  sha256: aa
- conda: https://conda.anaconda.org/conda-forge/noarch/cuda-version-12.9-h1_3.conda
  sha256: bb
- pypi: https://files.example/uuid7-0.1.0-py3-none-any.whl
  name: uuid7
  version: 0.1.0
""",
        encoding="utf-8",
    )
    return path


def test_seed_copies_when_absent_or_parent_changed(tmp_path):
    parent = _lock(tmp_path / "parent.lock", "2.2.6")
    ws = tmp_path / "ws"
    ws.mkdir()
    assert pc.seed_lock(parent, ws) is True
    assert (ws / "pixi.lock").read_bytes() == parent.read_bytes()
    sha = hashlib.sha256(parent.read_bytes()).hexdigest()
    assert (ws / ".seed").read_text(encoding="utf-8").strip() == sha
    (ws / "pixi.lock").write_text("host-extended", encoding="utf-8")
    assert pc.seed_lock(parent, ws) is False  # same parent: kept
    assert (ws / "pixi.lock").read_text(encoding="utf-8") == "host-extended"
    _lock(parent, "2.3.0")
    assert pc.seed_lock(parent, ws) is True  # parent changed
    assert "numpy-2.3.0" in (ws / "pixi.lock").read_text(encoding="utf-8")
    new_sha = hashlib.sha256(parent.read_bytes()).hexdigest()
    assert (ws / ".seed").read_text(encoding="utf-8").strip() == new_sha
    (ws / "pixi.lock").unlink()  # host lock gone, .seed still matches
    assert pc.seed_lock(parent, ws) is True
    assert (ws / "pixi.lock").read_bytes() == parent.read_bytes()


def test_seed_keeps_a_cuda_key_present_in_the_parent(tmp_path):
    parent = _lock(tmp_path / "parent.lock", "2.2.6")
    ws = tmp_path / "ws"
    ws.mkdir()
    assert pc.seed_lock(parent, ws) is True
    host = ws / "pixi.lock"
    assert pc.lock_versions(host, "linux-64-cuda") == {
        "numpy": "2.2.6",
        "uuid7": "0.1.0",
        "cuda-version": "12.9",
    }
    assert pc.drift(parent, host, "linux-64-cuda") == []


def test_lock_versions_reads_conda_and_pypi(tmp_path):
    v = pc.lock_versions(_lock(tmp_path / "l", "2.2.6"), "linux-64")
    assert v == {"numpy": "2.2.6", "uuid7": "0.1.0"}
    assert pc.lock_versions(tmp_path / "l", "win-64") == {}


def test_drift_lists_changed_and_absent_base_packages(tmp_path):
    parent = _lock(tmp_path / "p", "2.2.6")
    same = _lock(tmp_path / "s", "2.2.6")
    assert pc.drift(parent, same, "linux-64") == []
    moved = _lock(tmp_path / "m", "2.5.4")
    assert pc.drift(parent, moved, "linux-64") == [("numpy", "2.2.6", "2.5.4")]
    gone = tmp_path / "g"
    gone.write_text(
        "version: 6\nenvironments:\n  default:\n    packages:\n      linux-64: []\npackages: []\n",
        encoding="utf-8",
    )
    assert ("numpy", "2.2.6", None) in pc.drift(parent, gone, "linux-64")
