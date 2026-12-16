# Sample Lineage and Mixtures Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the dilute/combine flag branches with one rule set (`sample_ops`), record sample lineage (`parent_sample_label`), make registration in experiment code a one-line helper, and record MFC gas flows as stream samples whose cylinder and Alicat gas table are checked.

**Architecture:**
- A pure domain module, `helao/hexagon/domain/sample_ops.py`, computes every sample change as an `OpResult` (samples_in / samples_out / updated / links).
- The hte archive driver persists an `OpResult` through one path, `Archive.commit`. The archive custom-add actions, the PAL transfer and the new `archive_flow` action all use it.
- `sample_api` gains `parent_sample_label` and `etc` columns, an in-place `ALTER TABLE` migration, and label-based retrieval.
- On the ECMS station, the running config binds each MFC to its cylinder (`cylinder:`). Each sequence loads those cylinders and selects the matching Alicat gas. Every setpoint is recorded as a stream after the gas readback is checked against the cylinder.

**Tech Stack:** Python 3.14, pydantic v2 (with v1-style `validator` shims already used in the models), sqlite3 + pandas (`sample_api`), FastAPI action servers (`ActionHost`), pytest (+ pytest-asyncio), black.

**Spec:** `docs/superpowers/specs/2026-12-15-sample-lineage-mixtures-design.md` (approved; rulings folded in). Read it before any task; this plan argues from it.

---

## Decisions (ruled)

- **D1:** Delete `PAL_dilute`/`PAL_autodilute`, the private `dilute` params and `/new_ref_samples`, but only after a consumer search (Task 9 Step 0). Any consumer stops that removal. Then update the frozen checklist as an intended change.
- **D2:** No new `source` route param. `add_to_cell` converts a label or sample_no into the existing `source_*_in` stub.
- **D3:** Add an `etc TEXT` JSON column in the same migration as `parent_sample_label`.
- **D4:** Parse on read only, using the spec's table (`nM`, `n M`, `nmM`, `n%`, decimal comma, bare n, `pure`, unknown forms become None; a gas entry with M/mM gives None plus a warning). Stored strings are never rewritten.
- **D5:** A legacy row with no parent and `dilution_factor != 1` is divided by the factor; a factor <= 0 gives None.
- **D6:** Gas uses mole fractions. A cylinder summing above 1 is divided by 100 with a warning. Private analysis multiplies by 100 where it expects percent.
- **D7:** `archive_flow` merges partial flow sets into `etc.device_sccm`, and `reset` zeroes them.
- **D8/D11:** The calibration MFC (`Caligas`) is shared between an O2 cylinder and the calibration mix. The `Caligassecond` device becomes `Ar` and server key `CALIBRATIONMFCSECOND` becomes `ARMFC`. `Califlowrate_two_sccm` becomes `Arflowrate_sccm`, and old names stay accepted. `ecms3` sets `Caligas` to `gas: O2`, `Ar` to `gas: Ar` and `CO2` to `gas: CO2`. The new `ecms3_cal` differs only in `Caligas` `gas: CalMix`.
- **Cylinder binding:** The running config holds it, as `cylinder: <label>` per MFC device. It is required for `Caligas` and optional for CO2 and Ar. Every ECMS sequence starts by loading the configured cylinders and setting and checking the Alicat gas. A calibration sequence needs a calibration-mix cylinder on Caligas; a non-calibration sequence that flows Caligas (`O2flowrate_sccm`) needs O2. A mismatch is an error before any flow starts. There is no `cylinders` sequence param. `caligas_sample_no` is accepted, ignored, and logs a deprecation warning.
- **Alicat gas:**
  - Set: `select_gas` takes a string or a blend.
  - Record: `etc.device_gas` holds the readback from `get_gas`.
  - Check: a mismatch on a bound device raises; an unbound device is compared with the config `gas:` and warns.
  - A cylinder's `alicat_gas` lives in `etc`.
- **D9:** `ECMS_sub_alloff` zeroes `Ar` in hardware as well, and records `reset=True`.
- **D10:** `ECMS_sub_unload_cell` unloads only `cell1_we`, then records `archive_flow(reset=True)`. Ambient air is an `air` stock (N2 0.78, O2 0.21, Ar 0.01), recorded with `archive_flow(ambient=<air label>)`.
- **D12:** A scalar `also_custom` param on `archive_custom_query_sample`.
- **D13:** Old flag params stay in experiment signatures and are ignored.
- **D14:** `cell1_gas` uses the new position type `gas`. It accepts only GasSample. Adding gas to a flowing stream raises "use archive_flow"; adding to a static atmosphere mixes under rule 1; adding to an empty position loads the gas. Config key `headspace_ml` sets the static atmosphere's volume.
- **D15:** `stream()` takes pairs; helpers take `apm`; tests go in `helao/hexagon/tests/`; `draw` takes `kind`; `parent_assembly_label` moves to `SampleModel`.
- **D16:** A refused PAL transfer aborts the job.
- **D17:** Aliquots and remainders get dilution_factor 1.0.

### Escalated (not settled by the rulings; each step that depends on one is marked BLOCKED)

- **N1 (ruled: accept):** `/new_ref_samples` has a live hte consumer. The PAL `plan()` builds reference samples through `sample_shim.new_ref_samples` and the sample-state port. Under D1 its removal stops. *Rec:* keep the route and delete only its `combine_liquids`/`combine_gases` params, which have no consumer. (Task 9.)
- **N2 (ruled: accept):** `ECMS_sub_cali_second` and `ECMS_MS_calibration_second` flowed calibration gas through the second MFC, which is now `Ar`. With config binding, `Ar`'s cylinder is argon. *Rec:* retire them. Both stay importable and raise `ValueError` that points to `ECMS_MS_calibration` under `ecms3_cal`. (Task 13.)
- **N3 (ruled: accept):** A custom blend reads back from the Alicat as its slot name (`HELAO_mix`, as written by `set_gas_mixture`), not as its composition. *Rec:* check a blend by that name. The composition is trusted from `select_gas`. (Task 12.)
- **N4 (ruled: no `headspace_ml` for now; static atmosphere records volume 0 with a warning):** The ECMS cell headspace volume is unknown, and a static-atmosphere addition can exceed it. *Rec:* the child's composition is volume-weighted and its volume is capped at `headspace_ml`, with the excess vented. `headspace_ml` stays out of `ecms3` until the user gives the value; without it, a static atmosphere records volume 0 with a warning. (Tasks 7, 13.)
- **N5 (ruled: accept; prove on station in Task 18):** `_ecms_mfc` must check before the flow changes. It becomes `get_gas`, then `archive_flow` (`wait_for_previous`), then `set_flowrate` (`wait_for_previous`), then the hold valve. This adds a sub-second delay before each setpoint, including in pulse loops. Two abort paths are assumed, not proven: the orchestrator must stop on an action error (from `archive_flow`/`archive_mfc_gas`), and on a `ValueError` raised while an experiment expands (`ECMS_sub_load_cylinders` with no Caligas cylinder). *Rec:* accept, and verify both on the station with a deliberate mismatch (Task 18).
- **N6 (ruled: rename):** sequence params `Califlowrate_sccm_O2` -> `O2flowrate_sccm`, `califlowrate_sccm_Ar` -> `Arflowrate_sccm`, `PreExp_Califlowrate2_sccm` -> `PreExp_Arflowrate_sccm`. Old names stay in the signatures, accepted and mapped (D13). If a new name collides with an existing param in the same signature, stop and escalate. (Task 13.)
- **N7 (ruled: the ECMS user registers the O2, cal-mix, CO2 and Ar cylinders; add their labels to the configs when supplied. Task 13 Step 5 waits for them; all other steps proceed):** The cylinder labels are unknown: the O2 cylinder for `ecms3`, the calibration mix for `ecms3_cal`, and CO2 and Ar if they are bound. *Rec:* the user supplies them before Task 13 Step 5. Until then `Caligas` has no `cylinder`, and every sequence that flows Caligas fails at its first action, which is the intended behaviour.
- **Config access (ruled, not escalated):** experiments read cylinder bindings through a new `ActionPlanMaker.server_params(server_key)`. It reads `config_loader.CONFIG` at call time, can be overridden for tests through `ActionPlanMaker.helao_cfg`, and raises when CONFIG is not installed. Experiments run in the orchestrator process (`orch_dispatch.py`), whose launcher installs CONFIG (`launcher_bootstrap.py`). Experiments are expanded only when they become active (`_expand_experiment_actions`), so they read the config of the group that is actually running, even from a restored queue. `_expand_experiment_actions` passes only params named in the function signature, so the deprecated names must stay in the signatures (D13).

---

## Global Constraints

- Python 3.14 env. On this host the env is **pixi**, so `conda run -n helao` does not exist here. Every command runs through `$JOB/run.sh` (Task 0), which sources `activate_helao.sh` and sets `PYTHONPATH` to the worktree.
- Units: liquid `partial_molarity` is mol/L; gas `partial_molarity` is mole fraction; `None` means present with unknown concentration, which mixes by presence only (spec §1).
- `dilution_factor` = total volume / parent volume for `mix()` children. Every other new sample gets 1.0 (D17). The `-1` sentinel is never written again.
- `source` is ordered: parent first, then additions in the order added, duplicates removed in order.
- Missing supplier and lot entries are padded with `""` (they are `list[str]`). The merge key is `(chemical, supplier, lot_number)`.
- The domain allow-list is not to be weakened. `sample_ops.py` imports only the stdlib, `helao.core.models` and `helao.hexagon.domain`, enforced by `helao/hexagon/tests/test_boundaries.py`. Domain warnings go through `sample_ops.LOGGER`. `sample_api` points that at its helao logger, following the `sample_volume.py` precedent: a bare stdlib logger reaches ROOT, which has no helao handlers.
- Frozen route gate:
  - Never edit `helao/deploy/hte/tests/checklists/<module>.json`. The one exception is the D1 retirement in Task 9, done the way earlier retirements were: the entry is removed and the totals in `test_route_checklist.py` are lowered with a comment.
  - New routes go in `_additions.json`.
  - New scalar params go in `_param_additions.json`, with the exact pinned annotation and default.
- PUBLIC parent repo:
  - Never name a private deployment directory in any tracked parent-repo file (only `base`, `test` and `hte` may be named).
  - Private code is changed and committed only inside its own nested repo.
- No writes under `/mnt/wd4`, `/mnt/st2`, `/mnt/k`, `/mnt/j` or `/mnt/i`.
  - SQLite tests use pytest `tmp_path`, never a `db_root` from a config.
  - `run.sh` sets `HELAO_SOURCES_ROOT` to `$JOB/sources_tmp` for every run.
- Git:
  - Use `git -C <repo>` on every call.
  - Stage explicit paths only, and check `rev-parse --abbrev-ref HEAD` + `status --short` before each nested-repo commit.
  - Run `black` on the changed files right before each commit.
  - No push, no merge, no stash. Merging deploys through note1 autopull and needs owner approval.
- Text file IO uses `encoding="utf-8"`.
- Experiment/sequence `version=` numbers are not bumped; the spec does not ask for it.
- Every new or changed written field is documented in the owning README `## Outputs` table (output catalog rule, Task 14).
- No hardware moves in tests. MFC tests use a fake driver; nothing talks to a serial port.

## Review Focus

1. **A full draw with float noise.** Drawing `0.1 + 0.2` mL from a 0.3 mL source must leave it at 0 and `destroyed`, not raise. Pinned in Task 3 (`test_draw_whole_volume_with_float_noise_destroys_source`).
2. **Legacy concentration strings found in station DBs**: `0.1M`, `0.9 M`, `1mM`, `10%`, `100%`, `3,83M`, `pure`, `unknown`, `''`, `partial_molarity1`, `1mM to 5mM`, and gas rows reading `0.1M`. Each must parse to its table value or to None, and never crash a mix. Pinned in Task 2 (`test_conc_parse_table`).
3. **Cells already loaded with two same-type parts.** Today the default `combine=False` built these. A PAL aliquot from such a cell must draw from their combined content rather than refuse. Pinned in Task 3 (`test_draw_from_assembly_with_two_liquid_parts_mixes_them_first`).
4. **Experiments restored from `queues.pck` with old flags or old param names** (`combine_liquids`, `Califlowrate_two_sccm`, `caligas_sample_no`). They must run with the new behaviour and warn. Pinned in Task 8 (`test_old_flags_warn_once`) and Task 13 (`test_old_param_names_map`).
5. **A wrong cylinder or gas table at the start of a run**: a calibration sequence under `ecms3`, an Alicat left on N2, an unbound Ar MFC. These must stop before any flow, or warn for an unbound device. Pinned in Task 12 (`test_readback_*`, `test_role_*`) and Task 13 (`test_load_cylinders_orders_check_before_flow`).

---

## File map

| Repo | File | Responsibility |
|---|---|---|
| parent | `helao/core/models/sample.py` | `parent_sample_label`, `parent_assembly_label` on base, `SampleStatus.split`, widened `partial_molarity`, one-level `parts` with flattening |
| parent | `helao/hexagon/domain/sample_ops.py` (new) | `OpResult`, `components`, `mix`, `draw`, `combine`, `transfer`, `merge`, `assemble`, `stream`, `ambient`, `as_fraction` |
| parent | `helao/helpers/sample_api.py` | new columns + migration, label retrieval, flat unpack; later `update_vol` removal |
| parent | `helao/helpers/sample_positions.py` | `CustomTypes.gas`, `Custom.headspace_ml`; `dilution_allowed` removed (Task 14) |
| parent | `helao/hexagon/domain/sample_state.py`, `helao/hexagon/adapters/shared/sample_state.py` | `transfer` on the sample-state port; `dilute` dropped |
| parent | `helao/hexagon/domain/sample_volume.py` | deleted (Task 14) |
| hte | `servers/sample/archive_driver.py` | `commit`, `_custom_add` rewrite (gas position), `transfer_positions`, `flow`, gas checks, `create_samples` via `assemble`, flat unload, dict position config |
| hte | `servers/sample/sample_server.py` | deprecation shim, `db_get_sample`, `db_lineage`, `archive_flow`, `archive_mfc_gas`, `also_custom`, private `/transfer`; `/new_ref_samples` combine params and private `dilute` params removed |
| hte | `servers/mfc/{mfc_server,alicat_driver}.py` | `get_gas` and `select_gas` actions |
| hte | `servers/pal/{models,pal_reconciliation,sample_shim,pal_driver,pal_server}.py` | one `transfer` per PAL step; dilution fields and the `PAL_dilute`/`PAL_autodilute` routes removed |
| hte | `experiments/samples_exp.py` | `sample_ref`, `register_stock` (with `alicat_gas`), `add_to_cell`; `create_*` as wrappers |
| hte | `experiments/{ADSS,ANEC,CLAD,CSIL,ECHE,ECMS}_exp.py`, `sequences/{ADSS,ECMS}_seq.py` | call-site migration; ECMS flows, cylinder load, gas checks, renames |
| hte | `configs/ecms3.yml`, `configs/ecms3_cal.py` (new) | `cell1_gas` gas position, `mfc_*` positions; MFC `gas_position`/`gas`/`cylinder`; `ARMFC`/`Ar` rename |
| hte | `tests/checklists/{_additions,_param_additions,pal_server,sample_server}.json`, `tests/test_route_checklist.py` | gate entries; D1 retirement |
| private | call sites, ECMS-pattern configs, flow analysis | Phase 3, generic discovery |

Tests (new unless noted):
- `helao/core/tests/test_sample_lineage_model.py`
- `helao/core/tests/test_sample_positions_gas.py`
- `helao/hexagon/tests/test_sample_ops.py`
- `helao/core/tests/test_sample_api_lineage.py`
- `helao/deploy/hte/tests/sample_fakes.py` (helper)
- `helao/deploy/hte/tests/test_archive_commit.py`
- `helao/deploy/hte/tests/test_archive_combine.py` (rewritten)
- `helao/deploy/hte/tests/test_archive_gas_position.py`
- `helao/deploy/hte/tests/test_archive_flow.py`
- `helao/deploy/hte/tests/test_mfc_gas_actions.py`
- `helao/deploy/hte/tests/test_sample_server_lineage.py`
- `helao/deploy/hte/tests/test_samples_exp_helpers.py`
- `helao/deploy/hte/tests/test_ecms_caligas.py` (rewritten)
- `helao/deploy/hte/tests/test_seqexp_fixes.py` (updated for `ARMFC`)
- `helao/deploy/hte/servers/pal/tests/test_pal_reconciliation.py` (updated)
- `helao/deploy/hte/tests/test_pal_golden_master.py` (updated)
- `helao/deploy/hte/tests/test_low_w3_hte_fixes.py` (the PAL_dilute test removed)

Task count: Phase 0: 1 · Phase 1 (parent): 5 · Phase 2 (hte, plus parent commits in Tasks 7, 9 and 14): 10 (Tasks 6–12, 12b, 13–14) · Phase 3 (private): 3 · Phase 4 (stations): 1 = **20 tasks**.

---

## Phase 0 — Worktrees and baseline

### Task 0: Worktrees, run wrapper, baseline sweep

**Files:**
- Create: `$JOB/run.sh` (scratch, untracked; outside every repo)

**Interfaces:**
- Produces: `$JOB` (the job dir); `$W=$JOB/wt` (parent worktree on branch `sample-lineage`); `$H=$W/helao/deploy/hte` (hte worktree on branch `sample-lineage`); private deployment worktrees at `$W/helao/deploy/<d>` (detached at their default branch until Phase 3); `$JOB/run.sh <cmd...>`; `$JOB/baseline.fail`.

Never `git switch` inside the shared clone at `/mnt/STORAGE/repos/helao/helao-async`. Other sessions use it. All work happens in the worktrees.

- [ ] **Step 1: Create worktrees**

```bash
HA=/mnt/STORAGE/repos/helao/helao-async
JOB=${CLAUDE_JOB_DIR:-$HOME/.cache/helao-jobs}/sample-lineage
W=$JOB/wt
mkdir -p "$JOB"
git -C "$HA" worktree add -b sample-lineage "$W" unstable
git -C "$HA/helao/deploy/hte" worktree add -b sample-lineage "$W/helao/deploy/hte" main
for p in "$HA"/helao/deploy/*/; do
  d=$(basename "$p")
  case "$d" in base|test|hte|__pycache__|.omc) continue;; esac
  [ "$(git -C "$p" rev-parse --show-toplevel 2>/dev/null)" = "${p%/}" ] || continue
  b=$(git -C "$p" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null || echo origin/main)
  git -C "$p" worktree add --detach "$W/helao/deploy/$d" "${b#origin/}"
done
git -C "$W" status --short; git -C "$W/helao/deploy/hte" rev-parse --abbrev-ref HEAD
```

Expected: a clean status, then `sample-lineage`.

- [ ] **Step 2: Write the run wrapper**

```bash
cat > "$JOB/run.sh" <<'EOF'
#!/usr/bin/env bash
# Run a command in the helao env against the sample-lineage worktree.
JOB="$(cd "$(dirname "$0")" && pwd)"
source /mnt/STORAGE/repos/helao/helao-async/activate_helao.sh >/dev/null 2>&1 || { echo "no helao env" >&2; exit 1; }
mkdir -p "$JOB/sources_tmp"
cd "$JOB/wt" || exit 1
export PYTHONPATH="$JOB/wt" HELAO_SOURCES_ROOT="$JOB/sources_tmp"
exec "$@"
EOF
chmod +x "$JOB/run.sh"
"$JOB/run.sh" python -c "import helao, sys; print(helao.__file__)"
```

Expected: the path printed is under `$JOB/wt/`.

- [ ] **Step 3: Start the baseline sweep (background command 1)**

```bash
( "$JOB/run.sh" python run_tests.py > "$JOB/baseline.log" 2>&1; echo $? > "$JOB/baseline.done" )
```

- [ ] **Step 4: Watch it (background command 2, a separate call; never `pgrep -f`)**

```bash
for i in $(seq 1 720); do [ -f "$JOB/baseline.done" ] && break; sleep 15; done; echo "rc=$(cat "$JOB/baseline.done" 2>/dev/null || echo TIMEOUT)"; tail -5 "$JOB/baseline.log"
```

- [ ] **Step 5: Record the failing set**

```bash
grep -E '^  (FAIL|TIMEOUT) ' "$JOB/baseline.log" | awk '{print $2}' | sort > "$JOB/baseline.fail"; wc -l < "$JOB/baseline.fail"
```

Expected: a number, usually 0. Keep this file. Every later sweep is compared against it with `comm -13`.

---

## Phase 1 — Parent repo (`$W`, branch `sample-lineage`)

### Task 1: Sample model fields, `split`, one-level assemblies

**Files:**
- Modify: `helao/core/models/sample.py` (imports :6, `SampleUnion` forward ref :30, `SampleStatus` :60-89, `SampleModel` fields :146-157, `GasSample` end :395, `AssemblySample` :398-451, `model_rebuild` :489)
- Test: `helao/core/tests/test_sample_lineage_model.py`

**Interfaces:**
- Produces:
  - `SampleModel.parent_sample_label: Optional[str]`
  - `SampleModel.parent_assembly_label: Optional[str]` (moved from `AssemblySample`)
  - `SampleModel.partial_molarity: list[float | str | None]`
  - `SampleStatus.split`
  - `AssemblySample.parts: list[PartUnion]`, with `PartUnion = Annotated[Union[LiquidSample, GasSample, SolidSample], Field(discriminator="sample_type")]`
  - `_flatten_parts(value) -> list`

- [ ] **Step 1: Write the failing test**

```python
"""Sample-model additions from the sample lineage spec (§1): lineage fields,
SampleStatus.split, widened partial_molarity, one-level assemblies."""

from helao.core.models.sample import (
    AssemblySample,
    LiquidSample,
    SampleStatus,
    SampleType,
    SolidSample,
    object_to_sample,
)


def test_lineage_fields_default_to_none_and_round_trip():
    s = LiquidSample(volume_ml=1.0)
    assert s.parent_sample_label is None
    assert s.parent_assembly_label is None
    s2 = LiquidSample.model_validate(
        {"volume_ml": 1.0, "parent_sample_label": "h__liquid__3"}
    )
    assert s2.model_dump()["parent_sample_label"] == "h__liquid__3"


def test_split_status_exists():
    assert SampleStatus.split.value == "split"


def test_partial_molarity_accepts_numbers_strings_and_none():
    s = LiquidSample(chemical=["a", "b", "c"], partial_molarity=[0.5, "0.1 M", None])
    assert s.partial_molarity == [0.5, "0.1 M", None]


def test_old_record_without_new_fields_validates():
    old = {
        "global_label": "h__liquid__3097",
        "sample_type": "liquid",
        "sample_no": 3097,
        "chemical": ["KH2PO4"],
        "partial_molarity": ["0.05 M"],
        "supplier": ["Sigma"],
        "lot_number": ["SLCC0585"],
        "volume_ml": 0.2,
        "dilution_factor": 1.0,
    }
    s = object_to_sample(old)
    assert s.parent_sample_label is None
    assert s.partial_molarity == ["0.05 M"]


def test_nested_assembly_record_loads_flattened():
    record = {
        "sample_type": "assembly",
        "parts": [
            {
                "sample_type": "assembly",
                "parts": [{"sample_type": "liquid", "sample_no": 1, "volume_ml": 2.0}],
            },
            {"sample_type": "solid", "plate_id": 5, "sample_no": 7},
            None,
        ],
    }
    a = object_to_sample(record)
    assert [p.sample_type for p in a.parts] == [SampleType.liquid, SampleType.solid]


def test_direct_construction_flattens_nested_assembly():
    inner = AssemblySample(parts=[LiquidSample(sample_no=1, volume_ml=1.0)])
    outer = AssemblySample(parts=[inner, SolidSample(plate_id=5, sample_no=7)])
    assert [p.sample_type for p in outer.parts] == [SampleType.liquid, SampleType.solid]
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/core/tests/test_sample_lineage_model.py -q`
Expected: FAIL. `parent_sample_label` is an unknown attribute, `SampleStatus.split` is missing, and nested parts are not flattened.

- [ ] **Step 3: Implement**

In `helao/core/models/sample.py`:

1. Import line :6: drop `ForwardRef`, giving `from typing import Annotated, Literal, Optional, Union`. Delete line :30 `SampleUnion = ForwardRef("SampleUnion")` and the final line `AssemblySample.model_rebuild()`.
2. In `SampleStatus`, after `unloaded = "unloaded"`, add the member and its docstring line (`split: An assembly part, or an assembly, replaced after a removal.`):

```python
    # an assembly part, or an assembly, replaced after a removal (lineage spec rules 4-5)
    split = "split"
```

3. In `SampleModel`, replace `partial_molarity: list[str] = Field(default=[])` with `partial_molarity: list[float | str | None] = Field(default=[])`. After `source: list[str] = Field(default=[])`, add:

```python
    # lineage (spec 2026-12-15): the single direct predecessor, and the assembly
    # this sample is a part of; both None for samples with no predecessor
    parent_sample_label: Optional[str] = None
    parent_assembly_label: Optional[str] = None
```

Update the class docstring:
- `partial_molarity (list[float | str | None]): Final per-component concentration: mol/L for liquid, mole fraction for gas; None = present, unknown.`
- add `parent_sample_label (Optional[str]): Direct predecessor's label.`
- add `parent_assembly_label (Optional[str]): Label of the assembly this sample is a part of.`

4. After the `GasSample` class (before `AssemblySample`), add:

```python
PartUnion = Annotated[
    Union[LiquidSample, GasSample, SolidSample],
    Field(discriminator="sample_type"),
]


def _flatten_parts(value) -> list:
    """Flatten nested assemblies to their leaf parts and drop empty entries (spec rule 3)."""
    flat = []
    for part in value or []:
        if part is None:
            continue
        if isinstance(part, dict):
            stype, inner = part.get("sample_type"), part.get("parts")
        else:
            stype, inner = getattr(part, "sample_type", None), getattr(part, "parts", None)
        if stype is None:
            continue
        if stype == SampleType.assembly:
            flat.extend(_flatten_parts(inner))
        else:
            flat.append(part)
    return flat
```

5. In `AssemblySample`:
   - Replace `parts: list[SampleUnion] = Field(default=[])` with `parts: list[PartUnion] = Field(default=[])`.
   - Delete the `parent_assembly_label` line; it now comes from `SampleModel`.
   - Replace the body of `validate_parts` with `return _flatten_parts(value)` and give it the docstring `"""Flatten nested assemblies one level (spec rule 3); None -> []."""`.
   - In the class docstring, change `parts (list)` to `parts (list): Liquid, gas or solid samples, never assemblies.` and delete the `parent_assembly_label` line.

- [ ] **Step 4: Run the new test, then the record-compat tests**

```bash
"$JOB/run.sh" python -m pytest helao/core/tests/test_sample_lineage_model.py -q
"$JOB/run.sh" python run_tests.py --filter helao/core/tests
"$JOB/run.sh" python run_tests.py --filter helao/hexagon/tests
```

Expected: the new test passes. In the two filtered sweeps, no file outside `$JOB/baseline.fail` has FAIL. That covers the existing act/prc/S3 record fixtures passing `model_validate`.

- [ ] **Step 5: Commit**

```bash
"$JOB/run.sh" black helao/core/models/sample.py helao/core/tests/test_sample_lineage_model.py
git -C "$W" add helao/core/models/sample.py helao/core/tests/test_sample_lineage_model.py
git -C "$W" commit -m "feat(sample): lineage fields, split status, one-level assemblies"
```

---

### Task 2: `sample_ops` — `components`, `mix`, `OpResult`

**Files:**
- Create: `helao/hexagon/domain/sample_ops.py`
- Test: `helao/hexagon/tests/test_sample_ops.py`

**Interfaces:**
- Consumes: Task 1 models.
- Produces:
  - `OpResult(samples_in: list, samples_out: list, updated: list, links: list[tuple[sample, str, sample]])`
  - `components(sample) -> dict[tuple[str, str, str], Optional[float]]`
  - `mix(a, b) -> LiquidSample | GasSample`
  - private helpers used by Tasks 3–4: `_blend(weighted)`, `_set_components(sample, conc)`, `_new_from(template, **update)`, `_src(sample)`, `_dedupe(labels)`, `_FLUID`, `EPS`
  - `_conc(value, kind) -> float | None` (the D4 parse table) and the module attribute `LOGGER`, which Task 5 repoints

- [ ] **Step 1: Write the failing test**

```python
"""sample_ops: pure sample operations (sample lineage spec §2).

Every expected value is computed by hand in the comment beside it, never by
calling the function under test.
"""

import pytest

from helao.core.models.sample import GasSample, LiquidSample
from helao.hexagon.domain import sample_ops as ops


def liq(no, vol, chems, **kw):
    s = LiquidSample(
        sample_no=no,
        machine_name="h",
        volume_ml=vol,
        chemical=list(chems),
        partial_molarity=list(chems.values()),
        **kw,
    )
    s.global_label = f"h__liquid__{no}"
    return s


def gas(no, vol, chems, **kw):
    s = GasSample(
        sample_no=no,
        machine_name="h",
        volume_ml=vol,
        chemical=list(chems),
        partial_molarity=list(chems.values()),
        **kw,
    )
    s.global_label = f"h__gas__{no}"
    return s


def test_mix_volume_weights_each_component():
    a = liq(1, 10.0, {"NaCl": 1.0})
    b = liq(2, 5.0, {"NaCl": 0.4, "KOH": 3.0})
    child = ops.mix(a, b)
    # NaCl: (10*1.0 + 5*0.4) / 15 = 12/15 = 0.8 ; KOH: (5*3.0) / 15 = 1.0
    assert child.chemical == ["NaCl", "KOH"]
    assert child.partial_molarity == pytest.approx([0.8, 1.0])
    assert child.volume_ml == 15.0
    assert child.dilution_factor == pytest.approx(1.5)  # 15 / 10
    assert child.parent_sample_label == "h__liquid__1"
    assert child.source == ["h__liquid__1", "h__liquid__2"]
    assert child.global_label is None
    assert child.status == ["created"]


def test_mix_keys_on_chemical_supplier_and_lot():
    a = liq(1, 10.0, {"NaCl": 1.0}, supplier=["S"], lot_number=["A"])
    b = liq(2, 10.0, {"NaCl": 1.0}, supplier=["S"], lot_number=["B"])
    child = ops.mix(a, b)
    # different lots stay separate: each 10*1.0/20 = 0.5
    assert child.chemical == ["NaCl", "NaCl"]
    assert child.lot_number == ["A", "B"]
    assert child.partial_molarity == pytest.approx([0.5, 0.5])


def test_mix_none_is_presence_only_and_wins_over_numbers():
    a = liq(1, 10.0, {"H2O": None, "NaCl": 1.0, "X": None})
    b = liq(2, 10.0, {"H2O": None, "X": 2.0})
    child = ops.mix(a, b)
    conc = dict(zip(child.chemical, child.partial_molarity))
    assert conc["H2O"] is None
    assert conc["X"] is None  # None in one input, numeric in the other -> None
    assert conc["NaCl"] == pytest.approx(0.5)  # 10*1.0 / 20


def test_mix_gas_uses_same_arithmetic():
    a = gas(1, 30.0, {"CO2": 1.0})
    b = gas(2, 10.0, {"O2": 0.2, "Ar": 0.8})
    child = ops.mix(a, b)
    # CO2 30/40 = 0.75; O2 10*0.2/40 = 0.05; Ar 10*0.8/40 = 0.2
    assert child.sample_type == "gas"
    assert child.partial_molarity == pytest.approx([0.75, 0.05, 0.2])


def test_mix_refuses_different_types():
    with pytest.raises(ValueError):
        ops.mix(liq(1, 1.0, {}), gas(2, 1.0, {}))


@pytest.mark.parametrize(
    "raw,liquid,gas_",
    [
        ("0.1M", 0.1, None),
        ("0.9 M", 0.9, None),
        ("1mM", 0.001, None),  # 1 / 1000
        ("10%", None, 0.1),  # 10 / 100
        ("100%", None, 1.0),
        ("3,83M", 3.83, None),  # decimal comma
        ("0.5", 0.5, 0.5),
        (2, 2.0, 2.0),
        ("pure", None, 1.0),
        ("Pure", None, 1.0),
        ("unknown", None, None),
        ("", None, None),
        ("partial_molarity1", None, None),
        ("1mM to 5mM", None, None),
        ("sat.", None, None),
        (None, None, None),
    ],
)
def test_conc_parse_table(raw, liquid, gas_):
    from helao.core.models.sample import SampleType

    got_l = ops._conc(raw, SampleType.liquid)
    got_g = ops._conc(raw, SampleType.gas)
    assert got_l == (pytest.approx(liquid) if liquid is not None else None)
    assert got_g == (pytest.approx(gas_) if gas_ is not None else None)


def test_gas_with_molar_unit_warns_once_per_string(caplog):
    import logging

    ops._warn_molar_gas.cache_clear()
    with caplog.at_level(logging.WARNING):
        assert ops.components(gas(1, 1.0, {"O2": "0.1M"})) == {("O2", "", ""): None}
        ops.components(gas(2, 1.0, {"O2": "0.1M"}))
    assert sum("0.1M" in r.getMessage() for r in caplog.records) == 1


def test_components_never_rewrites_stored_strings():
    s = liq(1, 1.0, {"a": "0.05 M"})
    assert ops.components(s) == {("a", "", ""): 0.05}
    assert s.partial_molarity == ["0.05 M"]


def test_components_rescales_legacy_diluted_rows():
    legacy = liq(1, 1.0, {"NaCl": "1.0 M"}, dilution_factor=2.0)
    assert ops.components(legacy) == {("NaCl", "", ""): 0.5}  # 1.0 / 2.0
    sentinel = liq(2, 1.0, {"NaCl": 1.0}, dilution_factor=-1)
    assert ops.components(sentinel) == {("NaCl", "", ""): None}
    child = liq(3, 1.0, {"NaCl": 1.0}, dilution_factor=2.0)
    child.parent_sample_label = "h__liquid__1"  # new-style row: stored final
    assert ops.components(child) == {("NaCl", "", ""): 1.0}


def test_components_pads_short_supplier_lists_and_unknowns_duplicates():
    s = liq(1, 1.0, {"NaCl": 1.0, "KOH": 2.0}, supplier=["S"])
    assert list(ops.components(s)) == [("NaCl", "S", ""), ("KOH", "", "")]
    dup = LiquidSample(chemical=["NaCl", "NaCl"], partial_molarity=[1.0, 2.0])
    assert ops.components(dup) == {("NaCl", "", ""): None}
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_sample_ops.py -q`
Expected: FAIL with `ImportError: cannot import name 'sample_ops'`.

- [ ] **Step 3: Implement `helao/hexagon/domain/sample_ops.py`**

```python
"""Pure sample operations: draw, combine, transfer, mix, assemble, stream.

Spec: docs/superpowers/specs/2026-12-15-sample-lineage-mixtures-design.md.
No I/O and no database. New samples carry no ``global_label``; the archive
driver's ``commit`` persists them, assigns labels and resolves ``links``.
Imports stay inside the domain allow-list (tests/test_boundaries.py).
"""

import logging
import re
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

from helao.core.models.sample import (
    AssemblySample,
    GasSample,
    LiquidSample,
    SampleInheritance,
    SampleStatus,
    SampleType,
)

__all__ = [
    "OpResult",
    "components",
    "mix",
    "draw",
    "combine",
    "transfer",
    "merge",
    "assemble",
    "stream",
    "ambient",
    "as_fraction",
]

EPS = 1e-9  # mL; absorbs float noise in volume comparisons
_FLUID = (SampleType.liquid, SampleType.gas)
# Domain modules may not import helao_logging; sample_api points this at its
# helao logger at import (a bare stdlib logger reaches ROOT, which has no handlers).
LOGGER = logging.getLogger(__name__)
# "<number>[unit]" with unit M, mM or %; a decimal comma counts as a point
_NUM = re.compile(
    r"^\s*([-+]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][-+]?\d+)?)\s*(mM|M|%)?\s*$"
)

Key = tuple[str, str, str]


@dataclass
class OpResult:
    """What one operation did.

    ``samples_in``/``samples_out`` map onto an action's samples_in/samples_out.
    ``updated`` holds existing samples changed in place (volume, status).
    ``links`` holds ``(sample, field, new_sample)``: at commit, ``sample.<field>``
    becomes ``new_sample``'s label; for ``field == "source"`` the label is
    appended. The last entry of ``samples_out`` from ``combine``/``assemble``/
    ``draw`` (from an assembly) is always the new top-level sample.
    """

    samples_in: list = field(default_factory=list)
    samples_out: list = field(default_factory=list)
    updated: list = field(default_factory=list)
    links: list = field(default_factory=list)


def merge(*results: OpResult) -> OpResult:
    """Concatenate results in order (``transfer`` = draw then combine)."""
    out = OpResult()
    for r in results:
        out.samples_in += r.samples_in
        out.samples_out += r.samples_out
        out.updated += r.updated
        out.links += r.links
    return out


def _dedupe(labels) -> list[str]:
    return list(dict.fromkeys(x for x in labels if x))


def _src(sample) -> list[str]:
    """A persisted sample's own label, else the labels it was made from."""
    return [sample.global_label] if sample.global_label else list(sample.source)


@lru_cache(maxsize=None)
def _warn_molar_gas(text: str) -> None:
    """One warning per distinct string (station DBs hold thousands of these rows)."""
    LOGGER.warning(f"gas partial_molarity '{text}' has a molar unit; read as unknown")


def _conc(value, kind) -> Optional[float]:
    """One stored concentration in the type's unit (spec §1 parse table); read-only."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text.lower() == "pure":
        return 1.0 if kind == SampleType.gas else None
    m = _NUM.match(text)
    if not m:
        return None
    num, unit = float(m.group(1).replace(",", ".")), m.group(2)
    if unit is None:
        return num
    if unit == "%":
        return num / 100.0 if kind == SampleType.gas else None
    if kind == SampleType.gas:
        _warn_molar_gas(text)
        return None
    return num / 1000.0 if unit == "mM" else num


def _legacy_scale(sample) -> Optional[float]:
    """1/dilution_factor for pre-lineage diluted rows (stock values + factor), else 1."""
    df = getattr(sample, "dilution_factor", None)
    if sample.parent_sample_label is not None or df is None or df == 1.0:
        return 1.0
    if df <= 0:
        return None
    return 1.0 / df


def components(sample) -> dict[Key, Optional[float]]:
    """Final per-component concentration keyed by (chemical, supplier, lot)."""
    n = len(sample.chemical)

    def pad(xs):
        return [xs[i] if i < len(xs) and xs[i] is not None else "" for i in range(n)]

    pm = list(sample.partial_molarity) + [None] * max(0, n - len(sample.partial_molarity))
    scale = _legacy_scale(sample)
    out: dict[Key, Optional[float]] = {}
    for chem, sup, lot, raw in zip(
        sample.chemical, pad(sample.supplier), pad(sample.lot_number), pm
    ):
        key = (chem, sup, lot)
        c = _conc(raw, sample.sample_type)
        if c is not None:
            c = None if scale is None else c * scale
        # a key listed twice in one row (legacy concatenation): unknown
        out[key] = None if key in out else c
    return out


def _blend(weighted) -> dict[Key, Optional[float]]:
    """Weight-averaged components of ``[(sample, weight), ...]`` (volume or sccm)."""
    total = sum(w for _, w in weighted)
    moles: dict[Key, Optional[float]] = {}
    for sample, w in weighted:
        for key, c in components(sample).items():
            if key in moles and moles[key] is None:
                continue
            moles[key] = None if c is None else moles.get(key, 0.0) + c * w
    return {
        k: (None if m is None or total <= 0 else m / total) for k, m in moles.items()
    }


def _set_components(sample, conc: dict) -> None:
    keys = list(conc)
    sample.chemical = [k[0] for k in keys]
    sample.supplier = [k[1] for k in keys]
    sample.lot_number = [k[2] for k in keys]
    sample.partial_molarity = [conc[k] for k in keys]


_RESET = {
    "global_label": None,
    "sample_no": None,
    "sample_creation_timecode": None,
    "last_update": None,
    "sample_hash": None,
    "machine_name": None,
    "server_name": None,
    "sample_creation_action_uuid": None,
    "sample_creation_experiment_uuid": None,
    "parent_sample_label": None,
    "parent_assembly_label": None,
}


def _new_from(template, **update):
    """A new, unpersisted sample copied from ``template`` with identity reset."""
    new = template.model_copy(deep=True)
    fields = {
        **_RESET,
        "action_uuid": [],
        "status": [SampleStatus.created],
        "inheritance": SampleInheritance.receive_only,
        "source": [],
        "etc": {},
        **update,
    }
    for k, v in fields.items():
        setattr(new, k, v)
    return new


def mix(a, b):
    """A new sample holding ``a`` plus ``b`` (same liquid or gas type), volume-weighted."""
    if a.sample_type != b.sample_type or a.sample_type not in _FLUID:
        raise ValueError(f"cannot mix {a.sample_type} with {b.sample_type}")
    va, vb = a.volume_ml or 0.0, b.volume_ml or 0.0
    total = va + vb
    child = _new_from(
        a,
        volume_ml=total,
        dilution_factor=total / va if va > 0 else 1.0,
        parent_sample_label=a.global_label or a.parent_sample_label,
        source=_dedupe(_src(a) + _src(b)),
    )
    _set_components(child, _blend([(a, va), (b, vb)]))
    if isinstance(child, LiquidSample):
        if a.ph != getattr(b, "ph", None):
            child.ph = None
        if a.electrolyte != getattr(b, "electrolyte", None):
            child.electrolyte = None
    return child
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_sample_ops.py helao/hexagon/tests/test_boundaries.py -q`
Expected: PASS. The boundary test passing proves `sample_ops` stays inside the domain allow-list.

- [ ] **Step 5: Mutation check (spec §4)**

In `_blend`, temporarily change `moles.get(key, 0.0) + c * w` to `moles.get(key, 0.0) + c` and `total = sum(w for _, w in weighted)` to `total = len(weighted)`. Run:
`"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_sample_ops.py::test_mix_volume_weights_each_component -q`
Expected: **FAIL**. NaCl becomes (1.0+0.4)/2 = 0.7, not 0.8. Revert both lines, then confirm the revert is clean: `git -C "$W" diff --stat helao/hexagon/domain/sample_ops.py` should show nothing beyond the new untracked file, and the test passes again.

- [ ] **Step 6: Commit**

```bash
"$JOB/run.sh" black helao/hexagon/domain/sample_ops.py helao/hexagon/tests/test_sample_ops.py
git -C "$W" add helao/hexagon/domain/sample_ops.py helao/hexagon/tests/test_sample_ops.py
git -C "$W" commit -m "feat(domain): sample_ops components and volume-weighted mix"
```

---

### Task 3: `sample_ops` — `draw`, `combine`, `transfer`, `assemble`

**Files:**
- Modify: `helao/hexagon/domain/sample_ops.py` (append)
- Test: `helao/hexagon/tests/test_sample_ops.py` (append)

**Interfaces:**
- Consumes: Task 2 helpers.
- Produces:
  - `draw(src, vol: float, kind: Optional[str] = None) -> tuple[sample, OpResult]`
  - `combine(dest | None, aliquot) -> OpResult`
  - `transfer(src, vol, dest, kind=None) -> OpResult`
  - `assemble(parts: list) -> OpResult`
  - For `combine`/`assemble`, the last `samples_out` entry is the dest's new top-level sample. For `draw` from an assembly, the last `samples_out` entry is the source's new assembly.

- [ ] **Step 1: Append the failing tests**

```python
from helao.core.models.sample import AssemblySample, SampleStatus, SolidSample


def cell(parts, no=1):
    a = AssemblySample(parts=parts, sample_position="cell1_we")
    a.global_label = f"h__assembly__cell1_we__{no}"
    return a


def solid():
    return SolidSample(plate_id=5, sample_no=7)  # label legacy__solid__5_7


def linked(result, obj, name, target):
    return any(o is obj and f == name and t is target for o, f, t in result.links)


def test_draw_free_sample_reduces_in_place_and_keeps_label():
    src = liq(1, 10.0, {"NaCl": 1.0})
    aliquot, r = ops.draw(src, 4.0)
    assert src.global_label == "h__liquid__1" and src.volume_ml == 6.0
    assert r.updated == [src] and r.samples_out == []
    assert r.samples_in[0].volume_ml == 10.0  # state before the draw
    assert aliquot.volume_ml == 4.0 and aliquot.global_label is None
    assert aliquot.parent_sample_label == "h__liquid__1"
    assert aliquot.source == ["h__liquid__1"]
    assert aliquot.partial_molarity == [1.0]
    assert aliquot.dilution_factor == 1.0


def test_draw_whole_volume_with_float_noise_destroys_source():
    src = liq(1, 0.3, {"NaCl": 1.0})
    _, r = ops.draw(src, 0.1 + 0.2)  # 0.30000000000000004
    assert src.volume_ml == 0
    assert SampleStatus.destroyed in src.status


@pytest.mark.parametrize("vol", [0.0, -1.0, 10.5])
def test_draw_refuses_bad_volume(vol):
    with pytest.raises(ValueError):
        ops.draw(liq(1, 10.0, {}), vol)


def test_draw_refuses_solid():
    with pytest.raises(ValueError):
        ops.draw(solid(), 1.0)


def test_draw_from_assembly_part_spec_example():
    a1 = cell([solid(), liq(11, 10.0, {"NaCl": 1.0})])
    l1 = a1.parts[1]
    aliquot, r = ops.draw(a1, 1.0)
    assert aliquot.volume_ml == 1.0
    assert aliquot.parent_sample_label == a1.global_label
    assert [s.global_label for s in r.samples_in] == [a1.global_label]
    rest, a2 = r.samples_out
    assert rest.volume_ml == 9.0 and rest.parent_sample_label == "h__liquid__11"
    assert rest.status == ["created", "incorporated"]
    assert a2.parent_sample_label == a1.global_label
    assert [p.sample_type for p in a2.parts] == ["solid", "liquid"]
    assert a2.parts[1] is rest
    assert SampleStatus.split in a1.status and SampleStatus.split in l1.status
    assert l1 in r.updated and a1 in r.updated
    assert linked(r, rest, "parent_assembly_label", a2)


def test_draw_from_assembly_with_two_liquid_parts_mixes_them_first():
    a = cell([liq(1, 6.0, {"NaCl": 1.0}), liq(2, 2.0, {"NaCl": 0.2})])
    aliquot, r = ops.draw(a, 4.0)
    # combined content: (6*1.0 + 2*0.2) / 8 = 6.4/8 = 0.8, 8 mL
    assert aliquot.partial_molarity == pytest.approx([0.8])
    rest, a2 = r.samples_out
    assert rest.volume_ml == pytest.approx(4.0)
    assert rest.partial_molarity == pytest.approx([0.8])
    assert rest.parent_sample_label == "h__liquid__1"
    assert all(SampleStatus.split in p.status for p in a.parts)
    assert [p.sample_type for p in a2.parts] == ["liquid"]


def test_draw_from_mixed_assembly_needs_kind():
    a = cell([liq(1, 5.0, {"NaCl": 1.0}), gas(2, 5.0, {"CO2": 1.0})])
    with pytest.raises(ValueError):
        ops.draw(a, 1.0)
    aliquot, _ = ops.draw(a, 1.0, kind="gas")
    assert aliquot.sample_type == "gas"


def test_draw_all_of_a_part_leaves_no_remainder():
    a = cell([solid(), liq(1, 2.0, {"NaCl": 1.0})])
    _, r = ops.draw(a, 2.0)
    assert [s.sample_type for s in r.samples_out] == ["assembly"]
    assert [p.sample_type for p in r.samples_out[0].parts] == ["solid"]


@pytest.mark.parametrize("dest", [None, LiquidSample.model_construct(sample_type=None)])
def test_combine_into_empty_dest_makes_aliquot_the_sample(dest):
    aliquot, _ = ops.draw(liq(1, 10.0, {"NaCl": 1.0}), 1.0)
    r = ops.combine(dest, aliquot)
    assert r.samples_out == [aliquot] and r.samples_in == []


def test_combine_same_type_free_sample_mixes_into_child():
    dest = liq(5, 10.0, {"NaCl": 1.0})
    aliquot, _ = ops.draw(liq(6, 20.0, {"NaCl": 0.4, "KOH": 3.0}), 5.0)
    r = ops.combine(dest, aliquot)
    (child,) = r.samples_out
    # NaCl (10*1.0 + 5*0.4)/15 = 0.8 ; KOH 5*3.0/15 = 1.0
    assert child.partial_molarity == pytest.approx([0.8, 1.0])
    assert child.parent_sample_label == "h__liquid__5"
    assert child.source == ["h__liquid__5", "h__liquid__6"]
    assert SampleStatus.merged in dest.status and r.updated == [dest]
    assert [s.global_label for s in r.samples_in] == ["h__liquid__5"]


def test_combine_other_type_free_sample_assembles():
    dest = gas(5, 10.0, {"CO2": 1.0})
    aliquot, _ = ops.draw(liq(6, 20.0, {"NaCl": 1.0}), 5.0)
    r = ops.combine(dest, aliquot)
    part, asm = r.samples_out
    assert part is aliquot and asm.sample_type == "assembly"
    assert [p.sample_type for p in asm.parts] == ["gas", "liquid"]
    assert aliquot.status == ["created", "incorporated"]
    assert SampleStatus.incorporated in dest.status
    assert asm.source == ["h__gas__5"]
    assert linked(r, asm, "source", aliquot)
    assert linked(r, dest, "parent_assembly_label", asm)


def test_combine_onto_solid_assembles():
    aliquot, _ = ops.draw(liq(6, 20.0, {"NaCl": 1.0}), 5.0)
    r = ops.combine(solid(), aliquot)
    assert r.samples_out[-1].sample_type == "assembly"


def test_combine_into_assembly_mixes_same_type_part():
    a1 = cell([solid(), liq(11, 10.0, {"NaCl": 1.0})])
    l1 = a1.parts[1]
    aliquot, _ = ops.draw(liq(6, 20.0, {"NaCl": 0.4, "KOH": 3.0}), 5.0)
    r = ops.combine(a1, aliquot)
    mixed, a2 = r.samples_out
    assert mixed.partial_molarity == pytest.approx([0.8, 1.0])  # as above
    assert mixed.parent_sample_label == "h__liquid__11"
    assert a2.parent_sample_label == a1.global_label
    assert a2.source == [a1.global_label, "h__liquid__6"]
    assert [p.sample_type for p in a2.parts] == ["solid", "liquid"]
    assert SampleStatus.merged in a1.status and SampleStatus.merged in l1.status
    assert linked(r, mixed, "parent_assembly_label", a2)


def test_combine_into_assembly_without_that_type_adds_part():
    a1 = cell([solid()])
    aliquot, _ = ops.draw(liq(6, 20.0, {"NaCl": 1.0}), 5.0)
    r = ops.combine(a1, aliquot)
    part, a2 = r.samples_out
    assert part is aliquot
    assert [p.sample_type for p in a2.parts] == ["solid", "liquid"]


def test_transfer_is_draw_then_combine():
    src = liq(6, 20.0, {"NaCl": 1.0})
    dest = liq(5, 10.0, {"NaCl": 0.0})
    r = ops.transfer(src, 5.0, dest)
    assert [s.global_label for s in r.samples_in] == ["h__liquid__6", "h__liquid__5"]
    assert src.volume_ml == 15.0
    (child,) = r.samples_out
    assert child.partial_molarity == pytest.approx([1 / 3])  # 5*1.0 / 15


def test_assemble_flattens_nested_input():
    inner = cell([solid()], no=9)
    r = ops.assemble([inner, liq(1, 2.0, {"NaCl": 1.0})])
    asm = r.samples_out[-1]
    assert [p.sample_type for p in asm.parts] == ["solid", "liquid"]
    assert SampleStatus.incorporated in inner.status
    assert asm.source[0] == inner.global_label


def test_assemble_mixes_two_parts_of_one_type():
    l1, l2 = liq(1, 10.0, {"NaCl": 1.0}), liq(2, 5.0, {"NaCl": 0.4})
    r = ops.assemble([l1, l2])
    asm = r.samples_out[-1]
    (part,) = asm.parts
    assert part.partial_molarity == pytest.approx([0.8])  # (10 + 2)/15
    assert SampleStatus.merged in l1.status and SampleStatus.merged in l2.status
    assert r.samples_out == [part, asm]
```

Add `LiquidSample` to the existing model import at the top of the test file if it is not already there.

- [ ] **Step 2: Run them and confirm they fail**

Run: `"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_sample_ops.py -q`
Expected: the new tests fail with `AttributeError: module ... has no attribute 'draw'`.

- [ ] **Step 3: Append the implementation to `sample_ops.py`**

```python
def _incorporate(part) -> None:
    part.status = [SampleStatus.created, SampleStatus.incorporated]
    part.inheritance = SampleInheritance.allow_both


def _aliquot(content, vol, parent, source):
    out = _new_from(
        content,
        volume_ml=vol,
        dilution_factor=1.0,
        parent_sample_label=parent,
        source=source,
    )
    _set_components(out, components(content))
    return out


def draw(src, vol: float, kind: Optional[str] = None):
    """Take ``vol`` mL out of ``src``; return ``(aliquot, OpResult)``.

    A free liquid/gas keeps its label and loses volume (rule 6). A draw from an
    assembly replaces the part and the assembly with new samples (rules 4-5);
    ``kind`` picks the part type when the assembly holds both liquid and gas.
    The aliquot is not in ``samples_out``: ``combine`` decides whether it is
    persisted.
    """
    if vol <= 0:
        raise ValueError(f"draw volume must be > 0 mL, got {vol}")
    if src.sample_type == SampleType.assembly:
        return _draw_from_assembly(src, vol, kind)
    if src.sample_type not in _FLUID:
        raise ValueError(f"cannot draw from a {src.sample_type} sample")
    if vol > src.volume_ml + EPS:
        raise ValueError(
            f"cannot draw {vol} mL from {src.global_label}, which holds {src.volume_ml} mL"
        )
    before = deepcopy(src)
    aliquot = _aliquot(src, vol, parent=src.global_label, source=_src(src))
    src.volume_ml -= vol
    if src.volume_ml <= EPS:
        src.zero_volume()
    src.inheritance = SampleInheritance.give_only
    return aliquot, OpResult(samples_in=[before], updated=[src])


def _draw_from_assembly(asm, vol, kind):
    fluid = [p for p in asm.parts if p.sample_type in _FLUID]
    if kind is None:
        kinds = {p.sample_type for p in fluid}
        if len(kinds) != 1:
            raise ValueError(
                f"assembly {asm.global_label} holds {len(kinds)} fluid types; pass kind"
            )
        kind = kinds.pop()
    same = [p for p in fluid if p.sample_type == kind]
    if not same:
        raise ValueError(f"assembly {asm.global_label} has no {kind} part")
    content = same[0]
    for extra in same[1:]:  # legacy cells: two parts of one type are one volume
        content = mix(content, extra)
    if vol > content.volume_ml + EPS:
        raise ValueError(
            f"cannot draw {vol} mL from {asm.global_label}, whose {kind} holds {content.volume_ml} mL"
        )
    before = deepcopy(asm)
    aliquot = _aliquot(content, vol, parent=asm.global_label, source=_src(asm))
    kept = [deepcopy(p) for p in asm.parts if all(p is not s for s in same)]
    new_asm = _new_from(
        asm, parent_sample_label=asm.global_label, source=_src(asm), parts=kept
    )
    result = OpResult(samples_in=[before])
    remaining = content.volume_ml - vol
    if remaining > EPS:
        rest = _aliquot(
            content,
            remaining,
            parent=same[0].global_label,
            source=_dedupe(label for s in same for label in _src(s)),
        )
        _incorporate(rest)
        new_asm.parts.append(rest)
        result.samples_out.append(rest)
    for p in new_asm.parts:
        result.links.append((p, "parent_assembly_label", new_asm))
    for s in same:
        s.append_sample_status(SampleStatus.split)
    asm.append_sample_status(SampleStatus.split)
    result.updated += [*same, asm]
    result.samples_out.append(new_asm)
    return aliquot, result


def combine(dest, aliquot) -> OpResult:
    """Put ``aliquot`` into ``dest``, decided by sample type only (spec §2.2)."""
    if dest is None or dest.sample_type is None:
        return OpResult(samples_out=[aliquot])
    if dest.sample_type == SampleType.assembly:
        return _combine_into_assembly(dest, aliquot)
    if dest.sample_type == aliquot.sample_type:
        before = deepcopy(dest)
        child = mix(dest, aliquot)
        dest.append_sample_status(SampleStatus.merged)
        return OpResult(samples_in=[before], samples_out=[child], updated=[dest])
    return assemble([dest, aliquot])


def _combine_into_assembly(asm, aliquot) -> OpResult:
    before = deepcopy(asm)
    same = next((p for p in asm.parts if p.sample_type == aliquot.sample_type), None)
    result = OpResult(samples_in=[before])
    kept = [deepcopy(p) for p in asm.parts if p is not same]
    if same is None:
        new_part = aliquot
    else:
        new_part = mix(same, aliquot)
        same.append_sample_status(SampleStatus.merged)
        result.updated.append(same)
    _incorporate(new_part)
    new_asm = _new_from(
        asm,
        parent_sample_label=asm.global_label,
        source=_dedupe(_src(asm) + _src(aliquot)),
        parts=kept + [new_part],
    )
    asm.append_sample_status(SampleStatus.merged)
    result.updated.append(asm)
    for p in new_asm.parts:
        result.links.append((p, "parent_assembly_label", new_asm))
    result.samples_out += [new_part, new_asm]
    return result


def transfer(src, vol: float, dest, kind: Optional[str] = None) -> OpResult:
    """``combine(dest, draw(src, vol))``: the call for PAL steps and additions."""
    aliquot, drawn = draw(src, vol, kind=kind)
    return merge(drawn, combine(dest, aliquot))


def assemble(parts: list) -> OpResult:
    """A new one-level assembly from ``parts`` (spec §2.5)."""
    result = OpResult()
    flat, source = [], []
    for p in parts:
        if p.global_label:
            result.samples_in.append(deepcopy(p))
        if p.sample_type == SampleType.assembly:
            p.append_sample_status(SampleStatus.incorporated)
            result.updated.append(p)
            source += _src(p)
            flat += [deepcopy(q) for q in p.parts]
        else:
            flat.append(p)
    final: list = []
    for p in flat:
        i = next(
            (
                j
                for j, q in enumerate(final)
                if q.sample_type == p.sample_type and p.sample_type in _FLUID
            ),
            None,
        )
        if i is None:
            final.append(p)
            continue
        child = mix(final[i], p)
        for q in (final[i], p):
            if q.global_label:
                q.append_sample_status(SampleStatus.merged)
                result.updated.append(q)
        final[i] = child
    asm = AssemblySample(
        status=[SampleStatus.created], inheritance=SampleInheritance.receive_only
    )
    asm.parts = final  # assign, not validate: keeps object identity for commit
    for p in final:
        if p.global_label:
            source.append(p.global_label)
            p.append_sample_status(SampleStatus.incorporated)
            p.inheritance = SampleInheritance.allow_both
            result.updated.append(p)
        else:
            _incorporate(p)
            result.samples_out.append(p)
            result.links.append((asm, "source", p))
        result.links.append((p, "parent_assembly_label", asm))
    asm.source = _dedupe(source)
    result.samples_out.append(asm)
    return result
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_sample_ops.py helao/hexagon/tests/test_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
"$JOB/run.sh" black helao/hexagon/domain/sample_ops.py helao/hexagon/tests/test_sample_ops.py
git -C "$W" add helao/hexagon/domain/sample_ops.py helao/hexagon/tests/test_sample_ops.py
git -C "$W" commit -m "feat(domain): sample_ops draw, combine, transfer, assemble"
```

---

### Task 4: `sample_ops` — `stream`, `ambient`, `as_fraction`

**Files:**
- Modify: `helao/hexagon/domain/sample_ops.py` (append)
- Test: `helao/hexagon/tests/test_sample_ops.py` (append)

**Interfaces:**
- Produces:
  - `stream(sources: list[tuple[GasSample, float]], prev: GasSample | None) -> OpResult`. Composition is weighted by sccm. `etc = {"flow_sccm": {label_or_"unbound:<gas>": sccm}, "total_flow_sccm": float}`, `volume_ml = 0`.
  - `as_fraction(sample) -> sample`: returns a copy divided by 100 when the numeric entries sum to more than 1 (D6), otherwise returns `sample` unchanged.
  - `ambient(air: GasSample, prev: GasSample | None, volume_ml: float = 0.0) -> OpResult`: a static atmosphere with air's composition (D10). It has `source=[air]`, `etc={"flow_sccm": {}, "total_flow_sccm": 0.0, "ambient": air label}` and parent `prev`, which becomes merged. The air stock is not reduced.

- [ ] **Step 1: Append the failing tests**

```python
def test_stream_flow_weights_mole_fractions_and_drops_zero_flow():
    co2 = gas(1, 50000.0, {"CO2": 1.0})
    cal = gas(2, 50000.0, {"O2": 0.1, "Ar": 0.9})
    n2 = gas(3, 50000.0, {"N2": 1.0})
    r = ops.stream([(co2, 18.0), (cal, 2.0), (n2, 0.0)], None)
    (s,) = r.samples_out
    # total 20 sccm: CO2 18/20 = 0.9; O2 2*0.1/20 = 0.01; Ar 2*0.9/20 = 0.09
    assert s.chemical == ["CO2", "O2", "Ar"]
    assert s.partial_molarity == pytest.approx([0.9, 0.01, 0.09])
    assert s.volume_ml == 0.0
    assert s.source == ["h__gas__1", "h__gas__2"]
    assert s.etc == {
        "flow_sccm": {"h__gas__1": 18.0, "h__gas__2": 2.0},
        "total_flow_sccm": 20.0,
    }
    assert [x.global_label for x in r.samples_in] == ["h__gas__1", "h__gas__2"]
    assert co2.volume_ml == 50000.0  # cylinders are not reduced by flows (rule 8)


def test_stream_links_previous_stream_as_merged_parent():
    prev = gas(9, 0.0, {"CO2": 1.0})
    r = ops.stream([(gas(1, 1.0, {"CO2": 1.0}), 5.0)], prev)
    assert r.samples_out[0].parent_sample_label == "h__gas__9"
    assert SampleStatus.merged in prev.status and r.updated == [prev]
    assert r.samples_in[-1].global_label == "h__gas__9"


def test_stream_all_off_destroys_previous_and_makes_no_stream():
    prev = gas(9, 0.0, {"CO2": 1.0})
    r = ops.stream([(gas(1, 1.0, {"CO2": 1.0}), 0.0)], prev)
    assert r.samples_out == []
    assert SampleStatus.destroyed in prev.status


def test_stream_unbound_placeholder_keys_by_gas_name():
    placeholder = GasSample(chemical=["Ar"], partial_molarity=[None])
    r = ops.stream([(placeholder, 3.0)], None)
    s = r.samples_out[0]
    assert s.source == [] and s.etc["flow_sccm"] == {"unbound:Ar": 3.0}
    assert s.partial_molarity == [None]


def test_as_fraction_converts_percent_cylinders_only():
    pct = gas(2, 1.0, {"O2": "10", "Ar": "90"})
    frac = ops.as_fraction(pct)
    assert frac.partial_molarity == pytest.approx([0.1, 0.9])
    assert pct.partial_molarity == ["10", "90"]  # input untouched
    pure = gas(1, 1.0, {"CO2": 1.0})
    assert ops.as_fraction(pure) is pure


def test_ambient_is_static_air_with_air_as_source():
    air = gas(7, 1e6, {"N2": 0.78, "O2": 0.21, "Ar": 0.01})
    prev = gas(9, 0.0, {"CO2": 1.0})
    r = ops.ambient(air, prev, volume_ml=5.0)
    (atm,) = r.samples_out
    assert atm.chemical == ["N2", "O2", "Ar"]
    assert atm.partial_molarity == pytest.approx([0.78, 0.21, 0.01])
    assert atm.volume_ml == 5.0
    assert atm.source == ["h__gas__7"]
    assert atm.parent_sample_label == "h__gas__9"
    assert atm.etc == {"flow_sccm": {}, "total_flow_sccm": 0.0, "ambient": "h__gas__7"}
    assert SampleStatus.merged in prev.status and r.updated == [prev]
    assert air.volume_ml == 1e6  # the stock is not drawn down
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_sample_ops.py -q`
Expected: FAIL with `has no attribute 'stream'`.

- [ ] **Step 3: Append the implementation**

```python
def stream(sources, prev=None) -> OpResult:
    """The gas stream for one set of MFC setpoints (spec §5, rules 7-9).

    ``sources`` is ``[(cylinder GasSample, sccm), ...]`` in device order. Zero
    flows are dropped; with none left, ``prev`` is destroyed (gas off).
    """
    live = [(s, float(f)) for s, f in sources if f > 0]
    result = OpResult(samples_in=[deepcopy(s) for s, _ in live if s.global_label])
    if prev is not None and prev.sample_type is not None:
        result.samples_in.append(deepcopy(prev))
        result.updated.append(prev)
    else:
        prev = None
    if not live:
        if prev is not None:
            prev.destroy_sample()
        return result
    total = sum(f for _, f in live)
    flow = {
        (s.global_label or f"unbound:{s.chemical[0] if s.chemical else '?'}"): f
        for s, f in live
    }
    out = GasSample(
        volume_ml=0.0,
        status=[SampleStatus.created],
        inheritance=SampleInheritance.receive_only,
        parent_sample_label=prev.global_label if prev is not None else None,
        source=_dedupe(s.global_label for s, _ in live),
        etc={"flow_sccm": flow, "total_flow_sccm": total},
    )
    _set_components(out, _blend(live))
    if prev is not None:
        prev.append_sample_status(SampleStatus.merged)
    result.samples_out.append(out)
    return result


def as_fraction(sample):
    """A copy in mole fractions when ``sample`` was registered in percent (D6)."""
    conc = components(sample)
    if sum(c for c in conc.values() if c is not None) <= 1.0 + 1e-6:
        return sample
    out = sample.model_copy(deep=True)
    _set_components(out, {k: (None if c is None else c / 100.0) for k, c in conc.items()})
    return out


def ambient(air, prev=None, volume_ml: float = 0.0) -> OpResult:
    """A static atmosphere of registered air (D10): 0 sccm, ``source=[air]``."""
    result = OpResult(samples_in=[deepcopy(air)])
    if prev is not None and prev.sample_type is not None:
        result.samples_in.append(deepcopy(prev))
        prev.append_sample_status(SampleStatus.merged)
        result.updated.append(prev)
        parent = prev.global_label
    else:
        parent = None
    out = GasSample(
        volume_ml=volume_ml,
        status=[SampleStatus.created],
        inheritance=SampleInheritance.receive_only,
        parent_sample_label=parent,
        source=_src(air),
        etc={"flow_sccm": {}, "total_flow_sccm": 0.0, "ambient": air.global_label},
    )
    _set_components(out, components(as_fraction(air)))
    result.samples_out.append(out)
    return result
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_sample_ops.py helao/hexagon/tests/test_boundaries.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
"$JOB/run.sh" black helao/hexagon/domain/sample_ops.py helao/hexagon/tests/test_sample_ops.py
git -C "$W" add helao/hexagon/domain/sample_ops.py helao/hexagon/tests/test_sample_ops.py
git -C "$W" commit -m "feat(domain): sample_ops stream, ambient and percent-to-fraction"
```

---

### Task 5: `sample_api` — columns, migration, label retrieval, flat unpack

**Files:**
- Modify: `helao/helpers/sample_api.py`. Touch points:
  - `__all__` (:9)
  - `_row_to_sampledict` (:170-194)
  - `_append_sample` json dump (:291-292)
  - `init_db` (:373-391)
  - `update_samples` json dump (:618-620)
  - `LiquidSampleAPI`, `GasSampleAPI` and `AssemblySampleAPI` (:665-712)
  - `SolidSampleAPI` (add a method)
  - `UnifiedSampleDataAPI` (add methods)
  - `unpack_samples_helper` (:1089-1140)
- Test: `helao/core/tests/test_sample_api_lineage.py`

**Interfaces:**
- Consumes: `sample_ops.components`.
- Produces:
  - `SampleModelAPI.get_by_label(label) -> sample | None`
  - `UnifiedSampleDataAPI.get_sample(label) -> sample | None`
  - `UnifiedSampleDataAPI.lineage(label) -> tuple[list, bool]` (the bool is `partial`)
  - `UnifiedSampleDataAPI.composition(label) -> dict`
  - `UnifiedSampleDataAPI.assembly_contents(label) -> list`
  - Columns `parent_sample_label TEXT` and `etc TEXT` (JSON) on the liquid, gas and assembly tables.

- [ ] **Step 1: Write the failing test**

```python
"""sample_api lineage additions (sample lineage spec §1 SQLite, §4 retrieval).

Every database here lives in pytest's tmp_path, never a configured db_root.
The UnifiedSampleDataAPI is built without its SolidSampleAPI (which would
construct the legacy plate client).
"""

import itertools
import sqlite3
import types
from socket import gethostname

import pytest

from helao.core.models.sample import AssemblySample, GasSample, LiquidSample, SolidSample
from helao.helpers.sample_api import (
    AssemblySampleAPI,
    GasSampleAPI,
    LiquidSampleAPI,
    UnifiedSampleDataAPI,
    unpack_samples_helper,
)


def _serv(tmp_path):
    clock = itertools.count(1)
    return types.SimpleNamespace(
        helaodirs=types.SimpleNamespace(db_root=str(tmp_path)),
        server=types.SimpleNamespace(machine_name="testhost", server_name="SAMPLE"),
        get_realtime_nowait=lambda: next(clock),
    )


async def _unified(tmp_path):
    serv = _serv(tmp_path)
    api = UnifiedSampleDataAPI.__new__(UnifiedSampleDataAPI)
    api._base = serv
    api.liquidAPI = LiquidSampleAPI(serv)
    api.gasAPI = GasSampleAPI(serv)
    api.assemblyAPI = AssemblySampleAPI(serv)
    api.solidAPI = None
    for sub in (api.liquidAPI, api.gasAPI, api.assemblyAPI):
        await sub.init_db()
    return api


@pytest.mark.asyncio
async def test_old_schema_db_gains_new_columns_with_null(tmp_path):
    db = tmp_path / f"{gethostname().lower()}__liquid_sample.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE liquid_sample(idx INTEGER PRIMARY KEY AUTOINCREMENT,"
        " global_label TEXT NOT NULL, sample_no INTEGER NOT NULL);"
    )
    con.execute("INSERT INTO liquid_sample(global_label, sample_no) VALUES ('x__liquid__1', 1);")
    con.commit()
    con.close()
    api = LiquidSampleAPI(_serv(tmp_path))
    await api.init_db()
    await api.init_db()  # idempotent: no duplicate-column error
    con = sqlite3.connect(db)
    cols = {r[1] for r in con.execute("PRAGMA table_info(liquid_sample);")}
    row = con.execute("SELECT parent_sample_label, etc FROM liquid_sample;").fetchone()
    con.close()
    assert {"parent_sample_label", "etc", "volume_ml"} <= cols
    assert row == (None, None)


@pytest.mark.asyncio
async def test_lineage_round_trip_and_partial(tmp_path):
    api = await _unified(tmp_path)
    [l1] = await api.liquidAPI.new_samples(
        [LiquidSample(volume_ml=10.0, chemical=["NaCl"], partial_molarity=[1.0])]
    )
    [l2] = await api.liquidAPI.new_samples(
        [LiquidSample(volume_ml=4.0, parent_sample_label=l1.global_label)]
    )
    [orphan] = await api.liquidAPI.new_samples(
        [LiquidSample(volume_ml=1.0, parent_sample_label="testhost__liquid__999")]
    )
    chain, partial = await api.lineage(l2.global_label)
    assert [s.global_label for s in chain] == ["testhost__liquid__2", "testhost__liquid__1"]
    assert partial is False
    chain, partial = await api.lineage(orphan.global_label)
    assert [s.global_label for s in chain] == ["testhost__liquid__3"]
    assert partial is True
    assert await api.composition(l1.global_label) == {("NaCl", "", ""): 1.0}
    assert await api.get_sample("testhost__liquid__404") is None
    assert await api.get_sample("not-a-label") is None


@pytest.mark.asyncio
async def test_etc_round_trips_through_sqlite(tmp_path):
    api = await _unified(tmp_path)
    [g] = await api.gasAPI.new_samples(
        [GasSample(volume_ml=0.0, etc={"total_flow_sccm": 20.0, "flow_sccm": {"a": 20.0}})]
    )
    got = await api.get_sample(g.global_label)
    assert got.etc == {"total_flow_sccm": 20.0, "flow_sccm": {"a": 20.0}}


@pytest.mark.asyncio
async def test_assembly_contents_lists_parts_one_level(tmp_path):
    api = await _unified(tmp_path)
    [l1] = await api.liquidAPI.new_samples([LiquidSample(volume_ml=3.0)])
    [a] = await api.assemblyAPI.new_samples(
        [AssemblySample(parts=[SolidSample(plate_id=5, sample_no=7), l1])]
    )
    parts = await api.assembly_contents(a.global_label)
    assert [(p.sample_type, p.get_vol_ml()) for p in parts] == [("solid", 0.0), ("liquid", 3.0)]


def test_unpack_samples_helper_is_flat():
    a = AssemblySample(
        parts=[LiquidSample(sample_no=1), SolidSample(plate_id=1, sample_no=2), GasSample(sample_no=3)]
    )
    liquids, solids, gases = unpack_samples_helper([a, GasSample(sample_no=4)])
    assert [s.sample_no for s in liquids] == [1]
    assert [s.sample_no for s in solids] == [2]
    assert [s.sample_no for s in gases] == [3, 4]
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/core/tests/test_sample_api_lineage.py -q`
Expected: FAIL. The columns are missing and `lineage`/`get_sample` are unknown attributes.

- [ ] **Step 3: Implement**

1. Imports: add `from helao.hexagon.domain import sample_ops` and `from helao.hexagon.domain.sample_ops import components` beside the existing `domain_update_vol` import. Right after the module's `LOGGER = ...` line add `sample_ops.LOGGER = LOGGER  # route domain warnings (D4 gas molar units) to helao logging`. `__all__` is unchanged in this task.
2. `_row_to_sampledict`: replace `val = [] if val is None else json.loads(val)` with:

```python
                if val is None:
                    val = {} if key == "etc" else []
                else:
                    val = json.loads(val)
```

3. In `_append_sample` change `dfdict.update({key: [json.dumps(dfdict[key])]})` to `dfdict.update({key: [json.dumps(dfdict[key], default=str)]})`, and in `update_samples` change `dfdict.update({key: json.dumps(dfdict[key])})` to `dfdict.update({key: json.dumps(dfdict[key], default=str)})`.
4. In `init_db`, replace the `else:` branch body with:

```python
            else:
                LOGGER.info(f"{self._sample_type} table found!")
                self._add_missing_columns()
```

and add this method after `_create_init_db`:

```python
    def _add_missing_columns(self):
        """Add every schema column an older db lacks; old rows read NULL.

        Several servers on a host open the same file, so a concurrent ALTER
        may win the race: a duplicate-column error is expected and ignored.
        """
        existing = {
            row[1]
            for row in self._cur.execute(
                f"PRAGMA table_info({self._sample_type});"
            ).fetchall()
        }
        for name in self.column_names:
            if name in existing:
                continue
            try:
                self._cur.execute(
                    f"ALTER TABLE {self._sample_type} ADD COLUMN {name} "
                    f"{self.column_types[name].upper()};"
                )
                LOGGER.info(f"added column '{name}' to {self._sample_type}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e):
                    raise
        self._con.commit()
```

5. Add to `SampleModelAPI` (after `get_samples`):

```python
    async def get_by_label(self, label: str):
        """The newest row whose ``global_label`` is ``label``, or None."""
        while not self.ready:
            await asyncio.sleep(0.1)
        async with self._db_lock:
            await self._open_db()
            df = pd.read_sql_query(
                f"select * from {self._sample_type} where global_label = ? "
                "order by idx desc limit 1;",
                con=self._con,
                params=(label,),
            )
            self._close_db()
        sample = self._df_to_sample(df)
        return None if sample.sample_type is None else sample
```

6. Extra columns and json keys:
   - `LiquidSampleAPI`: `extra_columns="volume_ml REAL NOT NULL, ph REAL, dilution_factor REAL NOT NULL, electrolyte TEXT, parent_sample_label TEXT, etc TEXT"`, and after `super().__init__(...)` add `self._jsonkeys.append("etc")`.
   - `GasSampleAPI`: `extra_columns="volume_ml REAL NOT NULL, dilution_factor REAL NOT NULL, parent_sample_label TEXT, etc TEXT"` plus the same `self._jsonkeys.append("etc")`.
   - `AssemblySampleAPI`: `extra_columns="parts TEXT, parent_sample_label TEXT, etc TEXT"` and `self._jsonkeys += ["parts", "etc"]`, replacing the existing `append("parts")`.
   - Fix the `# ``parent_assembly_label``) are intentionally not persisted` comment in `__init__` to read `(e.g. ``parent_assembly_label``)`. It is still true for that field.
7. `SolidSampleAPI`: add

```python
    async def get_by_label(self, label: str):
        """Resolve ``<machine>__solid__<plate>_<sample_no>`` via the plate lookup."""
        machine, _, tail = label.split("__", 2)
        plate_id, _, sample_no = tail.rpartition("_")
        found = await self.get_samples(
            [SolidSample(machine_name=machine, plate_id=plate_id, sample_no=int(sample_no))]
        )
        return found[0] if found else None
```

8. `UnifiedSampleDataAPI`: add after `get_samples`:

```python
    def _api_for_label(self, label: str):
        parts = label.split("__")
        stype = parts[1] if len(parts) >= 3 else None
        return {
            "liquid": self.liquidAPI,
            "gas": self.gasAPI,
            "assembly": self.assemblyAPI,
            "solid": self.solidAPI,
        }.get(stype)

    async def get_sample(self, label: str):
        """The sample with ``global_label == label``; type from its ``__<type>__`` segment."""
        api = self._api_for_label(label)
        return None if api is None else await api.get_by_label(label)

    async def lineage(self, label: str) -> tuple[list, bool]:
        """Walk ``parent_sample_label`` to a root: ``(samples, partial)``.

        ``partial`` is True when a parent is not on this host's database.
        A cycle ends the walk.
        """
        chain, seen, cur = [], set(), label
        while cur and cur not in seen:
            seen.add(cur)
            sample = await self.get_sample(cur)
            if sample is None:
                return chain, True
            chain.append(sample)
            cur = sample.parent_sample_label
        return chain, False

    async def composition(self, label: str) -> dict:
        """``{(chemical, supplier, lot): concentration}`` from one row (rule 2)."""
        sample = await self.get_sample(label)
        return {} if sample is None else components(sample)

    async def assembly_contents(self, label: str) -> list:
        """An assembly's parts (one level), each with its fixed volume (rule 5)."""
        sample = await self.get_sample(label)
        if sample is None or sample.sample_type != SampleType.assembly:
            return []
        return list(sample.parts)
```

9. Replace the body of `unpack_samples_helper` (below its docstring; change the docstring's "walked recursively" sentence to "Assembly parts are one level deep (spec rule 3)."):

```python
    buckets = {SampleType.liquid: [], SampleType.solid: [], SampleType.gas: []}
    for sample in samples:
        members = sample.parts if sample.sample_type == SampleType.assembly else [sample]
        for s in members:
            if s.sample_type in buckets:
                buckets[s.sample_type].append(s)
    return buckets[SampleType.liquid], buckets[SampleType.solid], buckets[SampleType.gas]
```

- [ ] **Step 4: Run the tests and confirm they pass**

```bash
"$JOB/run.sh" python -m pytest helao/core/tests/test_sample_api_lineage.py -q
"$JOB/run.sh" python run_tests.py --filter test_sample_api
```

Expected: PASS. The existing `test_sample_api_*` files report no new FAIL compared with `$JOB/baseline.fail`.

- [ ] **Step 5: Commit, then run the Phase 1 sweep**

```bash
"$JOB/run.sh" black helao/helpers/sample_api.py helao/core/tests/test_sample_api_lineage.py
git -C "$W" add helao/helpers/sample_api.py helao/core/tests/test_sample_api_lineage.py
git -C "$W" commit -m "feat(sample_api): parent_sample_label/etc columns, migration, lineage retrieval"
```

Run the sweep and its watcher exactly as in Task 0 Steps 3–4, writing to `$JOB/p1.log`/`$JOB/p1.done`. Then:

```bash
grep -E '^  (FAIL|TIMEOUT) ' "$JOB/p1.log" | awk '{print $2}' | sort > "$JOB/p1.fail"; comm -13 "$JOB/baseline.fail" "$JOB/p1.fail"
```

Expected: no output, or only hte files that test the old combine/flatten behaviour (`test_archive_combine.py`). List any such file in the task report; Task 7 rewrites it.

---

## Phase 2 — hte repo (`$H`, branch `sample-lineage`)

Before every hte commit, run `git -C "$H" rev-parse --abbrev-ref HEAD` (expect `sample-lineage`) and `git -C "$H" status --short` (only your files). Paths in `git -C "$H" add` are relative to `$H`. Paths given to `run.sh` are relative to `$W`.

### Task 6: `Archive.commit` — one persistence path

**Files:**
- Create: `helao/deploy/hte/tests/sample_fakes.py`
- Modify: `helao/deploy/hte/servers/sample/archive_driver.py` (imports :26-75; add `commit` after `_update_samples` :1310-1319)
- Test: `helao/deploy/hte/tests/test_archive_commit.py`

**Interfaces:**
- Consumes: `sample_ops.OpResult`, `draw`, `combine`, `merge`.
- Produces: `Archive.commit(result: OpResult, action_uuid=None, experiment_uuid=None, timecode=None) -> tuple[list, list]`. It returns `(samples_in, samples_out)`, where `samples_out[i]` is the persisted form of `result.samples_out[i]`. Also produces the test helpers `sample_fakes.FakeDB`, `sample_fakes.make_archive(db, customs: dict, world_config=None)`, `sample_fakes.persist(db, sample)` and `sample_fakes.liquid(vol, chems)`, `sample_fakes.gas(vol, chems)`.

- [ ] **Step 1: Write the fake and the failing test**

`helao/deploy/hte/tests/sample_fakes.py`:

```python
"""In-memory stand-ins for archive tests: a label-keyed unified_db and a bare Archive."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

from helao.core.models.sample import GasSample, LiquidSample
from helao.deploy.hte.servers.sample.archive_driver import Archive
from helao.helpers.sample_positions import Custom, CustomTypes


class FakeDB:
    def __init__(self):
        self.rows, self.created, self.updates, self.n = {}, [], [], 0

    async def new_samples(self, samples):
        out = []
        for s in samples:
            s = deepcopy(s)
            self.n += 1
            s.sample_no, s.machine_name = self.n, "host"
            if s.sample_creation_timecode is None:
                s.sample_creation_timecode = self.n
            s.global_label = s.get_global_label()
            self.rows[s.global_label] = deepcopy(s)
            self.created.append(deepcopy(s))
            out.append(s)
        return out

    async def update_samples(self, samples):
        for s in samples:
            self.updates.append(deepcopy(s))
            self.rows[s.global_label] = deepcopy(s)

    async def get_samples(self, samples):
        labels = [s.global_label or s.get_global_label() for s in samples]
        return [deepcopy(self.rows[x]) for x in labels if x in self.rows]


def persist(db, sample):
    return asyncio.run(db.new_samples([sample]))[0]


def liquid(vol, chems):
    return LiquidSample(volume_ml=vol, chemical=list(chems), partial_molarity=list(chems.values()))


def gas(vol, chems):
    return GasSample(volume_ml=vol, chemical=list(chems), partial_molarity=list(chems.values()))


def make_archive(db, customs: dict, world_config=None):
    """``customs``: name -> (CustomTypes value, sample)."""
    archive = object.__new__(Archive)
    archive.unified_db = db
    archive.archivejson = None
    archive.world_config = world_config or {}
    archive.write_config = lambda: None
    archive.positions = SimpleNamespace(
        customs_dict={
            name: Custom(custom_name=name, custom_type=CustomTypes(kind), sample=sample)
            for name, (kind, sample) in customs.items()
        }
    )
    return archive
```

`helao/deploy/hte/tests/test_archive_commit.py`:

```python
"""Archive.commit persists an OpResult: parts before assemblies, links resolved."""

import asyncio
from uuid import UUID

from helao.core.models.sample import AssemblySample, NoneSample, SampleStatus, SolidSample
from helao.deploy.hte.tests.sample_fakes import FakeDB, liquid, make_archive, persist
from helao.hexagon.domain import sample_ops as ops


def test_commit_spec_example_cell_aliquot():
    db = FakeDB()
    l1 = persist(db, liquid(10.0, {"NaCl": 1.0}))
    a1 = persist(
        db, AssemblySample(parts=[SolidSample(plate_id=5, sample_no=7), l1], sample_position="cell1_we")
    )
    archive = make_archive(db, {"cell1_we": ("cell", a1)})
    aliquot, drawn = ops.draw(a1, 1.0)
    added = ops.combine(None, aliquot)
    samples_in, samples_out = asyncio.run(
        archive.commit(ops.merge(drawn, added), action_uuid=UUID(int=1))
    )
    rest, a2, al = samples_out
    assert [s.sample_type for s in samples_out] == ["liquid", "assembly", "liquid"]
    assert rest.parent_sample_label == l1.global_label
    assert al.parent_sample_label == a1.global_label
    assert a2.parent_sample_label == a1.global_label
    assert [p.global_label for p in a2.parts] == ["legacy__solid__5_7", rest.global_label]
    assert db.rows[rest.global_label].parent_assembly_label == a2.global_label
    assert db.rows[a2.global_label].parts[1].parent_assembly_label == a2.global_label
    assert SampleStatus.split in db.rows[a1.global_label].status
    assert SampleStatus.split in db.rows[l1.global_label].status
    assert [s.global_label for s in samples_in] == [a1.global_label]
    assert all(s.action_uuid == [UUID(int=1)] for s in samples_out)


def test_commit_appends_new_part_label_to_assembly_source():
    db = FakeDB()
    dest = persist(db, liquid(0.0, {}).model_copy(update={"sample_type": "liquid"}))
    archive = make_archive(db, {})
    solid = SolidSample(plate_id=5, sample_no=7)
    aliquot, _ = ops.draw(persist(db, liquid(5.0, {"NaCl": 1.0})), 1.0)
    result = ops.combine(solid, aliquot)
    _, out = asyncio.run(archive.commit(result))
    part, asm = out
    assert asm.source == ["legacy__solid__5_7", part.global_label]
    assert dest.global_label in db.rows  # unrelated rows untouched
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_commit.py -q`
Expected: FAIL with `AttributeError: 'Archive' object has no attribute 'commit'`.

- [ ] **Step 3: Implement**

In `archive_driver.py` add `from helao.hexagon.domain import sample_ops` with the other `helao` imports. After `_update_samples` add:

```python
    async def commit(
        self,
        result: "sample_ops.OpResult",
        action_uuid=None,
        experiment_uuid=None,
        timecode: Optional[int] = None,
    ) -> tuple[list[AnySample], list[AnySample]]:
        """Persist ``result``: insert new samples, resolve links, update changed rows.

        New samples are inserted parts-first so an assembly row stores its parts
        with labels. ``result.links`` are resolved after every insert. Returns
        ``(samples_in, samples_out)`` with ``samples_out`` in ``result`` order.
        """
        persisted: dict[int, AnySample] = {}
        new = result.samples_out
        assemblies = [s for s in new if s.sample_type == SampleType.assembly]
        for s in [s for s in new if s.sample_type != SampleType.assembly] + assemblies:
            if s.sample_type == SampleType.assembly:
                s.parts = [persisted.get(id(p), p) for p in s.parts]
            s.action_uuid = [action_uuid] if action_uuid is not None else []
            s.sample_creation_action_uuid = action_uuid
            s.sample_creation_experiment_uuid = experiment_uuid
            if timecode is not None:
                s.sample_creation_timecode = timecode
            rows = await self.unified_db.new_samples(samples=[s])
            if not rows:
                raise RuntimeError(f"could not persist a new {s.sample_type} sample")
            persisted[id(s)] = rows[0]
        changed: dict[int, AnySample] = {}
        for obj, name, target in result.links:
            row = persisted.get(id(obj), obj)
            label = persisted[id(target)].global_label
            if name == "source":
                row.source = list(dict.fromkeys([*row.source, label]))
            else:
                setattr(row, name, label)
            changed[id(row)] = row
        by_label = {r.global_label: r for r in persisted.values()}
        for s in assemblies:
            row = persisted[id(s)]
            row.parts = [by_label.get(p.global_label, p) for p in row.parts]
            changed[id(row)] = row
        for s in result.updated:
            if action_uuid is not None:
                s.action_uuid = [action_uuid]
            changed[id(s)] = s
        if changed:
            await self.unified_db.update_samples(samples=list(changed.values()))
        return list(result.samples_in), [persisted[id(s)] for s in new]
```

Delete the second test's stray line `dest = persist(...)` and its final assert if they fail to validate. They only check that unrelated rows survive; keep them if they pass.

- [ ] **Step 4: Run the test and confirm it passes**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_commit.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
"$JOB/run.sh" black helao/deploy/hte/servers/sample/archive_driver.py helao/deploy/hte/tests/sample_fakes.py helao/deploy/hte/tests/test_archive_commit.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/sample/archive_driver.py tests/sample_fakes.py tests/test_archive_commit.py
git -C "$H" commit -m "feat(sample): Archive.commit persists sample_ops results"
```

---

### Task 7: `_custom_add` on `transfer`; dilution and combine branches removed; gas positions

**Files:**
- Modify: `helao/deploy/hte/servers/sample/archive_driver.py`. Touch points:
  - `tray_update_position` :838-869
  - `custom_dilution_allowed` :896-901 (delete)
  - `custom_update_position` :952-986
  - `_unload_unpack_samples_helper` :1260-1308
  - `new_ref_samples` :1321-1444
  - `custom_add_liquid`/`custom_add_gas`/`_custom_add` :1446-1918
  - `create_samples` :1985-2028
  - the `update_vol` import (:61-65)
- Modify: `helao/deploy/hte/servers/sample/sample_server.py`. Touch points:
  - the add routes :634-747 (call sites only)
  - private `/tray_update_position` :1039-1053 and `/custom_update_position` :1062-1074 (call sites only)
  - `/new_ref_samples` :1076-1097 (call only)
- Modify (parent): `helao/helpers/sample_positions.py` (`CustomTypes`, `Custom`)
- Test: `helao/deploy/hte/tests/test_archive_combine.py` (rewrite), `helao/core/tests/test_sample_positions_gas.py`, `helao/deploy/hte/tests/test_archive_gas_position.py`

**Interfaces:**
- Consumes: `Archive.commit`, `sample_ops.draw/combine/merge/assemble/OpResult`.
- Produces:
  - `Archive.custom_add_liquid(custom, source_liquid_in, volume_ml, allow_empty=False, action=None)`
  - `Archive.custom_add_gas(custom, source_gas_in, volume_ml, action=None)`, both returning `(ErrorCodes, samples_in, samples_out)`
  - `Archive._custom_add(kind, custom, source_in, volume_ml, allow_empty, action)`
  - `tray_update_position(tray, slot, vial, sample)` and `custom_update_position(custom, sample)` with no `dilute`
  - `new_ref_samples(samples_in, sample_out_type, sample_position, action)` with no combine kwargs
  - `CustomTypes.gas`, `Custom.headspace_ml: Optional[float]`, `Custom.accepts(sample) -> bool` (parent)
  - `archive_driver._custom_from_config(name, spec) -> Custom`; `Archive._add_to_gas_position(...)`

- [ ] **Step 1: Rewrite the test file (failing)**

Replace `helao/deploy/hte/tests/test_archive_combine.py` with:

```python
"""Archive custom additions follow the lineage rules (spec rules 1-6), no flags."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from helao.core.error import ErrorCodes
from helao.core.models.sample import (
    AssemblySample,
    LiquidSample,
    NoneSample,
    SampleStatus,
    SolidSample,
)
from helao.deploy.hte.tests.sample_fakes import FakeDB, gas, liquid, make_archive, persist

ACTION = SimpleNamespace(action_uuid=uuid.UUID(int=1), experiment_uuid=uuid.UUID(int=2))
MAKE = {"liquid": liquid, "gas": gas}


def _add(archive, kind, source, volume_ml=1.0, allow_empty=False):
    if kind == "liquid":
        call = archive.custom_add_liquid(
            custom="cell1_we", source_liquid_in=source, volume_ml=volume_ml,
            allow_empty=allow_empty, action=ACTION,
        )
    else:
        call = archive.custom_add_gas(
            custom="cell1_we", source_gas_in=source, volume_ml=volume_ml, action=ACTION
        )
    return asyncio.run(call)


@pytest.mark.parametrize("kind", ["liquid", "gas"])
def test_same_kind_free_sample_mixes_into_child(kind):
    db = FakeDB()
    source = persist(db, MAKE[kind](100.0, {"NaCl": 1.0}))
    loaded = persist(db, MAKE[kind](3.0, {"NaCl": 0.2}))
    archive = make_archive(db, {"cell1_we": ("cell", loaded)})
    n_before = len(db.created)
    error, samples_in, samples_out = _add(archive, kind, source)
    assert error == ErrorCodes.none
    cell = archive.positions.customs_dict["cell1_we"].sample
    # (3*0.2 + 1*1.0) / 4 = 1.6/4 = 0.4
    assert cell.volume_ml == 4.0
    assert cell.partial_molarity == pytest.approx([0.4])
    assert cell.parent_sample_label == loaded.global_label
    assert cell.source == [loaded.global_label, source.global_label]
    assert len(db.created) - n_before == 1  # only the child; no throwaway aliquot row
    assert db.rows[source.global_label].volume_ml == 99.0
    assert SampleStatus.merged in db.rows[loaded.global_label].status
    assert [s.global_label for s in samples_in] == [source.global_label, loaded.global_label]


def test_into_assembly_mixes_same_kind_part():
    db = FakeDB()
    source = persist(db, liquid(100.0, {"NaCl": 1.0}))
    part = persist(db, liquid(3.0, {"NaCl": 0.2}))
    asm = persist(db, AssemblySample(parts=[SolidSample(plate_id=5, sample_no=7), part]))
    archive = make_archive(db, {"cell1_we": ("cell", asm)})
    error, _, samples_out = _add(archive, "liquid", source)
    assert error == ErrorCodes.none
    assert [s.sample_type for s in samples_out] == ["liquid", "assembly"]
    cell = archive.positions.customs_dict["cell1_we"].sample
    assert cell.parent_sample_label == asm.global_label
    liquid_part = [p for p in cell.parts if p.sample_type == "liquid"][0]
    assert liquid_part.volume_ml == 4.0
    assert liquid_part.partial_molarity == pytest.approx([0.4])


def test_reservoir_holding_a_sample_refuses_additions():
    db = FakeDB()
    source = persist(db, liquid(100.0, {"NaCl": 1.0}))
    loaded = persist(db, liquid(3.0, {"NaCl": 0.2}))
    archive = make_archive(db, {"cell1_we": ("reservoir", loaded)})
    error, _, _ = _add(archive, "liquid", source)
    assert error == ErrorCodes.not_allowed
    assert db.rows[source.global_label].volume_ml == 100.0


def test_empty_position_needs_allow_empty():
    db = FakeDB()
    source = persist(db, liquid(100.0, {"NaCl": 1.0}))
    archive = make_archive(db, {"cell1_we": ("cell", NoneSample())})
    assert _add(archive, "liquid", source)[0] == ErrorCodes.no_sample
    error, _, samples_out = _add(archive, "liquid", source, allow_empty=True)
    assert error == ErrorCodes.none
    cell = archive.positions.customs_dict["cell1_we"].sample
    assert cell.volume_ml == 1.0 and cell.parent_sample_label == source.global_label


def test_overdraw_is_not_available_and_changes_nothing():
    db = FakeDB()
    source = persist(db, liquid(0.5, {"NaCl": 1.0}))
    loaded = persist(db, liquid(3.0, {"NaCl": 0.2}))
    archive = make_archive(db, {"cell1_we": ("cell", loaded)})
    n_before = len(db.created)
    error, _, _ = _add(archive, "liquid", source)
    assert error == ErrorCodes.not_available
    assert len(db.created) == n_before
    assert db.rows[source.global_label].volume_ml == 0.5


def test_new_ref_samples_takes_no_combine_flags():
    db = FakeDB()
    archive = make_archive(db, {})
    a, b = liquid(3.0, {}), liquid(1.0, {})
    error, refs = asyncio.run(
        archive.new_ref_samples(
            samples_in=[a, b], sample_out_type="assembly", sample_position="cell1_we", action=ACTION
        )
    )
    assert error == ErrorCodes.none and [s.sample_type for s in refs] == ["assembly"]
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_combine.py -q`
Expected: FAIL. Today's code assembles instead of mixing, so the wrong sample types come out, and `custom_add_*` still requires flags in its signature.

- [ ] **Step 3: Implement in `archive_driver.py`**

1. Remove `update_vol` from the `from helao.helpers.sample_api import (...)` list.
2. `tray_update_position`: delete the `dilute: bool = False,` parameter. `custom_update_position`: delete `dilute: bool = False,`. Delete `custom_dilution_allowed` entirely.
3. `new_ref_samples`:
   - delete the `combine_liquids`/`combine_gases` parameters and their docstring sentence;
   - replace `source = list(set([...]))` with `source = list(dict.fromkeys(sample.get_global_label() for sample in samples_in))`;
   - replace the whole `elif len(samples_in) > 1:` block body with:

```python
        elif len(samples_in) > 1:
            # more than one input is always an assembly (one level, spec rule 3)
            sample_dict.update({"parts": samples_in})
            samples.append(AssemblySample.model_validate(sample_dict))
```

4. Replace `custom_add_liquid`, `custom_add_gas` and `_custom_add` (from `async def custom_add_liquid` through the `return error, samples_in_initial, samples_out` that ends `_custom_add`) with:

```python
    async def custom_add_liquid(
        self,
        custom: Optional[str] = None,
        source_liquid_in: Optional[LiquidSample] = None,
        volume_ml: float = 0.0,
        allow_empty: bool = False,
        action: Optional[Action] = None,
    ) -> tuple[ErrorCodes, list[AnySample], list[AnySample]]:
        """Transfer ``volume_ml`` of ``source_liquid_in`` into ``custom`` (see :meth:`_custom_add`).

        An empty position is refused unless ``allow_empty``, so a liquid is not
        recorded without the solid it was meant to wet.
        """
        return await self._custom_add(
            SampleType.liquid, custom, source_liquid_in, volume_ml, allow_empty, action
        )

    async def custom_add_gas(
        self,
        custom: Optional[str] = None,
        source_gas_in: Optional[GasSample] = None,
        volume_ml: float = 0.0,
        action: Optional[Action] = None,
    ) -> tuple[ErrorCodes, list[AnySample], list[AnySample]]:
        """Transfer ``volume_ml`` of ``source_gas_in`` into ``custom``; empty positions are refused."""
        return await self._custom_add(
            SampleType.gas, custom, source_gas_in, volume_ml, False, action
        )

    async def _custom_add(
        self,
        kind: SampleType,
        custom: Optional[str],
        source_in,
        volume_ml: float,
        allow_empty: bool,
        action: Optional[Action],
    ) -> tuple[ErrorCodes, list[AnySample], list[AnySample]]:
        """Draw from a reservoir sample and combine into ``custom`` (spec rules 1-6).

        Returns ``(error_code, samples_in, samples_out)``; on error nothing is
        written. Only cell positions accept additions to an existing sample.
        """
        if source_in is None:
            return ErrorCodes.no_sample, [], []
        found = await self.unified_db.get_samples(samples=[object_to_sample(source_in)])
        if not found:
            LOGGER.error(f"source {kind.value} '{source_in}' is not in db")
            return ErrorCodes.no_sample, [], []
        src = found[0]
        if src.sample_type != kind:
            LOGGER.error(f"Not a {kind.value} sample")
            return ErrorCodes.not_allowed, [], []
        if custom not in self.positions.customs_dict:
            return ErrorCodes.not_available, [], []
        pos = self.positions.customs_dict[custom]
        dest = deepcopy(pos.sample)
        if dest.sample_type is None:
            pristine = not dest.status and dest.inheritance is None
            if not (allow_empty and pristine):
                LOGGER.error(f"No sample is loaded in custom position '{custom}', load one first.")
                return ErrorCodes.no_sample, [], []
            dest = None
        else:
            fresh = await self.unified_db.get_samples(samples=[dest])
            if not fresh:
                LOGGER.error("invalid sample in custom position")
                return ErrorCodes.critical_error, [], []
            dest = fresh[0]
            if not pos.assembly_allowed():
                LOGGER.error(f"Cannot add sample to position {custom}")
                return ErrorCodes.not_allowed, [], []
        try:
            aliquot, drawn = sample_ops.draw(src, volume_ml)
            added = sample_ops.combine(dest, aliquot)
        except ValueError as e:
            LOGGER.error(f"addition refused: {e}")
            return ErrorCodes.not_available, [], []
        for s in added.samples_out:
            s.sample_position = custom
        try:
            samples_in, samples_out = await self.commit(
                sample_ops.merge(drawn, added),
                action_uuid=action.action_uuid if action else None,
                experiment_uuid=action.experiment_uuid if action else None,
            )
        except RuntimeError as e:
            LOGGER.error(str(e))
            return ErrorCodes.critical_error, [], []
        replaced, _ = await self.custom_replace_sample(custom=custom, sample=samples_out[-1])
        if not replaced:
            LOGGER.error(f"could not place the new sample in '{custom}'")
            return ErrorCodes.critical_error, samples_in, samples_out
        return ErrorCodes.none, samples_in, samples_out
```

5. `_unload_unpack_samples_helper`: replace the inner loop body (the `for part in sample.parts:` block) with a flat loop:

```python
                for part in sample.parts:
                    part.inheritance = SampleInheritance.allow_both
                    part.reset_sample_status(SampleStatus.recovered)
                    ret_samples_out.append(part)
```

Also change the docstring's "Recursively unpack" to "Unpack (one level)".

6. `create_samples`: replace the body after the `action is None` guard with:

```python
        samples_out = []
        for ref in reference_samples_in:
            if ref.sample_type == SampleType.assembly:
                parts = await self.unified_db.get_samples(samples=ref.parts)
                result = sample_ops.assemble(parts)
                result.samples_out[-1].sample_position = ref.sample_position
                result.samples_out[-1].comment = ref.comment
            else:
                ref.reset_sample_status(SampleStatus.created)
                ref.inheritance = SampleInheritance.receive_only
                ref.source = list(dict.fromkeys(ref.source))
                result = sample_ops.OpResult(samples_out=[ref])
            _, out = await self.commit(
                result,
                action_uuid=action.action_uuid,
                experiment_uuid=action.experiment_uuid,
            )
            samples_out.append(out[-1])
        return samples_out
```

Also update its docstring: "Stamps action UUIDs; assemblies go through ``sample_ops.assemble`` (one level, parts ``incorporated`` with ``parent_assembly_label``)."

7. Run `rg -n "dilute|combine_liquids|combine_gases|custom_dilution_allowed|update_vol" helao/deploy/hte/servers/sample/archive_driver.py` from `$W`. Expected: no hits except `dilution_factor` in the ICP-MS export.

- [ ] **Step 4: Adjust the `sample_server.py` call sites (the route params stay; D1, D13)**

- In `archive_custom_add_liquid`, replace the `app.driver.custom_add_liquid(...)` call with:

```python
        ) = await app.driver.custom_add_liquid(
            custom=active.action.action_params["custom"],
            source_liquid_in=active.action.action_params["source_liquid_in"],
            volume_ml=active.action.action_params["volume_ml"],
            allow_empty=active.action.action_params["allow_empty"],
            action=active.action,
        )
```

- In `archive_custom_add_gas`, do the same without `allow_empty`.
- In the private `/tray_update_position` and `/custom_update_position`, drop `dilute=dilute` from the driver call. Leave the route's `dilute` parameter in place for now: the shim still sends it until Task 9, and Task 9 Step 0 deletes it after the consumer search (D1).
- In `/new_ref_samples`, drop the two `combine_*=` kwargs from the driver call. The route params are removed in Task 9 Step 0 (N1).

The deprecation warning comes in Task 8.

- [ ] **Step 5: Run the tests and confirm they pass**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_combine.py helao/deploy/hte/tests/test_archive_commit.py -q
"$JOB/run.sh" python run_tests.py --filter helao/deploy/hte/tests
```

Expected: the two files pass. The hte sweep shows no new FAIL compared with `baseline.fail`, except PAL tests that still pass `dilute`/`dilute_type`; Task 9 fixes those. Record which files they are.

- [ ] **Step 6: Commit**

```bash
"$JOB/run.sh" black helao/deploy/hte/servers/sample/archive_driver.py helao/deploy/hte/servers/sample/sample_server.py helao/deploy/hte/tests/test_archive_combine.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/sample/archive_driver.py servers/sample/sample_server.py tests/test_archive_combine.py
git -C "$H" commit -m "feat(sample): custom additions via sample_ops transfer; drop dilute/combine branches"
```

- [ ] **Step 7: Gas position type, parent side (D14): write the failing test**

Create `helao/core/tests/test_sample_positions_gas.py`:

```python
"""Custom position type ``gas`` (D14): holds one GasSample, nothing else."""

from helao.core.models.sample import AssemblySample, GasSample, LiquidSample, SolidSample
from helao.helpers.sample_positions import Custom, CustomTypes


def test_gas_position_accepts_only_gas():
    pos = Custom(custom_name="cell1_gas", custom_type=CustomTypes.gas, headspace_ml=5.0)
    assert pos.load(LiquidSample(volume_ml=1.0))[0] is False
    assert pos.load(SolidSample(plate_id=1, sample_no=2))[0] is False
    assert pos.load(AssemblySample())[0] is False
    ok, _ = pos.load(GasSample(volume_ml=0.0))
    assert ok and pos.sample.sample_type == "gas"


def test_gas_position_roles_and_headspace_survives_unload():
    pos = Custom(custom_name="cell1_gas", custom_type="gas", headspace_ml=5.0)
    assert pos.assembly_allowed() is False
    assert pos.dest_allowed() is False
    assert pos.is_destroyed() is False
    assert pos.accepts(GasSample()) and not pos.accepts(LiquidSample())
    pos.load(GasSample(volume_ml=0.0))
    pos.unload()
    assert pos.headspace_ml == 5.0 and pos.sample.sample_type is None


def test_other_positions_accept_any_sample_type():
    pos = Custom(custom_name="cell1_we", custom_type="cell")
    assert pos.accepts(LiquidSample()) and pos.accepts(AssemblySample())
    assert pos.headspace_ml is None
```

Run: `"$JOB/run.sh" python -m pytest helao/core/tests/test_sample_positions_gas.py -q`
Expected: FAIL. `'gas' is not a valid CustomTypes`.

- [ ] **Step 8: Implement in `helao/helpers/sample_positions.py`**

- Add `gas = "gas"` to `CustomTypes`.
- In `Custom`, add the field `headspace_ml: Optional[float] = None` after `max_vol_ml`. Add docstring lines: `headspace_ml: Static-atmosphere volume of a ``gas`` position (mL); None when unknown.` and, under `custom_type`, `gas: holds one GasSample (flowing stream or static atmosphere).`
- Add this method:

```python
    def accepts(self, sample) -> bool:
        """False only for a non-gas sample offered to a ``gas`` position."""
        if self.custom_type != CustomTypes.gas or sample.sample_type is None:
            return True
        return sample.sample_type == SampleType.gas
```

- In `assembly_allowed` and `dest_allowed`, add `elif self.custom_type == CustomTypes.gas: return False` before the `else:` branch.
- At the top of `load`, add:

```python
        if not self.accepts(sample_in):
            LOGGER.error(f"'{self.custom_name}' holds gas only, not {sample_in.sample_type}")
            return False, NoneSample()
```

- Import `SampleType` from `helao.core.models.sample` if it is not already imported.

Run the test again. Expected: PASS. Then commit in the parent repo:

```bash
"$JOB/run.sh" black helao/helpers/sample_positions.py helao/core/tests/test_sample_positions_gas.py
git -C "$W" add helao/helpers/sample_positions.py helao/core/tests/test_sample_positions_gas.py
git -C "$W" commit -m "feat(positions): gas custom position type with headspace_ml"
```

- [ ] **Step 9: Gas position in the archive driver: write the failing test**

Create `helao/deploy/hte/tests/test_archive_gas_position.py`:

```python
"""Gas additions into a ``gas`` position (D14): empty, static, flowing, wrong kind."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from helao.core.error import ErrorCodes
from helao.core.models.sample import NoneSample, SampleStatus
from helao.deploy.hte.servers.sample.archive_driver import _custom_from_config
from helao.deploy.hte.tests.sample_fakes import FakeDB, gas, liquid, make_archive, persist

ACTION = SimpleNamespace(action_uuid=uuid.UUID(int=1), experiment_uuid=uuid.UUID(int=2))


def _archive(sample, headspace_ml=5.0):
    db = FakeDB()
    cyl = persist(db, gas(100.0, {"CO2": 1.0}))
    if sample is not None:
        sample = persist(db, sample)
    archive = make_archive(db, {"cell1_gas": ("gas", sample or NoneSample())})
    archive.positions.customs_dict["cell1_gas"].headspace_ml = headspace_ml
    return db, archive, cyl, sample


def _add(archive, source, volume_ml, kind="gas"):
    if kind == "gas":
        call = archive.custom_add_gas(
            custom="cell1_gas", source_gas_in=source, volume_ml=volume_ml, action=ACTION
        )
    else:
        call = archive.custom_add_liquid(
            custom="cell1_gas", source_liquid_in=source, volume_ml=volume_ml, action=ACTION
        )
    return asyncio.run(call)


def test_empty_gas_position_loads_static_atmosphere():
    db, archive, cyl, _ = _archive(None)
    error, _, samples_out = _add(archive, cyl, 1.0)
    assert error == ErrorCodes.none
    atm = archive.positions.customs_dict["cell1_gas"].sample
    assert atm.chemical == ["CO2"] and atm.partial_molarity == [1.0]
    assert atm.volume_ml == 5.0  # headspace_ml
    assert atm.parent_sample_label == cyl.global_label
    assert db.rows[cyl.global_label].volume_ml == 99.0


def test_static_atmosphere_mixes_by_volume_and_caps_at_headspace():
    db, archive, cyl, atm0 = _archive(gas(5.0, {"N2": 0.8, "O2": 0.2}))
    error, _, _ = _add(archive, cyl, 5.0)
    assert error == ErrorCodes.none
    atm = archive.positions.customs_dict["cell1_gas"].sample
    # N2 5*0.8/10 = 0.4 ; O2 5*0.2/10 = 0.1 ; CO2 5*1.0/10 = 0.5
    assert dict(zip(atm.chemical, atm.partial_molarity)) == pytest.approx(
        {"N2": 0.4, "O2": 0.1, "CO2": 0.5}
    )
    assert atm.volume_ml == 5.0  # capped at headspace_ml (N4)
    assert atm.parent_sample_label == atm0.global_label
    assert SampleStatus.merged in db.rows[atm0.global_label].status


def test_flowing_stream_refuses_gas_addition():
    flowing = gas(0.0, {"CO2": 1.0})
    flowing.etc = {"total_flow_sccm": 20.0}
    db, archive, cyl, _ = _archive(flowing)
    with pytest.raises(ValueError, match="use archive_flow"):
        _add(archive, cyl, 1.0)
    assert db.rows[cyl.global_label].volume_ml == 100.0


def test_liquid_into_gas_position_is_not_allowed():
    db, archive, _, _ = _archive(None)
    water = persist(db, liquid(10.0, {"H2O": None}))
    assert _add(archive, water, 1.0, kind="liquid")[0] == ErrorCodes.not_allowed


def test_position_config_accepts_dict_form():
    pos = _custom_from_config("cell1_gas", {"type": "gas", "headspace_ml": 5.0})
    assert (pos.custom_type.value, pos.headspace_ml) == ("gas", 5.0)
    assert _custom_from_config("cell1_we", "cell").custom_type.value == "cell"
```

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_gas_position.py -q`
Expected: FAIL. `ImportError: cannot import name '_custom_from_config'`.

- [ ] **Step 10: Implement in `archive_driver.py`**

1. Import `CustomTypes` from `helao.helpers.sample_positions` beside `Custom`. Add this module-level function:

```python
def _custom_from_config(name: str, spec) -> Custom:
    """A custom position from config: ``type`` or ``{type: ..., headspace_ml: ...}``."""
    if isinstance(spec, dict):
        return Custom(
            custom_name=name,
            custom_type=spec["type"],
            headspace_ml=spec.get("headspace_ml"),
        )
    return Custom(custom_name=name, custom_type=spec)
```

   In the position-config loop (`if key == "custom":`), replace the `Custom(custom_name=custom_name, custom_type=custom_type)` construction with `_custom_from_config(custom_name, custom_type)`.

2. In `custom_replace_sample`, after its existing destroyed and assembly checks, add:

```python
        if not self.positions.customs_dict[custom].accepts(sample):
            LOGGER.error(f"'{custom}' holds gas only")
            return False, NoneSample()
```

   Use the function's existing return shape; if it differs, check its other refusal branches and copy theirs.

3. In `_custom_add`, right after `pos = self.positions.customs_dict[custom]`, add:

```python
        if pos.custom_type == CustomTypes.gas:
            return await self._add_to_gas_position(kind, custom, pos, src, volume_ml, action)
```

4. Add after `_custom_add`:

```python
    async def _add_to_gas_position(self, kind, custom, pos, src, volume_ml, action):
        """Gas position (D14): empty loads a static atmosphere; static mixes (rule 1);
        a flowing stream refuses, because gas added to a flow is an archive_flow source.
        """
        if kind != SampleType.gas:
            LOGGER.error(f"position '{custom}' holds gas only")
            return ErrorCodes.not_allowed, [], []
        dest = None
        if pos.sample.sample_type is not None:
            fresh = await self.unified_db.get_samples(samples=[pos.sample])
            dest = fresh[0] if fresh else deepcopy(pos.sample)
        if dest is not None and (dest.etc or {}).get("total_flow_sccm", 0) > 0:
            raise ValueError(
                f"'{custom}' holds a flowing gas stream; use archive_flow to add a gas source"
            )
        if pos.headspace_ml is None:
            LOGGER.warning(f"'{custom}' has no headspace_ml; static atmosphere volume recorded as 0")
        try:
            aliquot, drawn = sample_ops.draw(src, volume_ml)
            added = sample_ops.combine(dest, aliquot)
        except ValueError as e:
            LOGGER.error(f"addition refused: {e}")
            return ErrorCodes.not_available, [], []
        atmosphere = added.samples_out[-1]
        atmosphere.sample_position = custom
        # ponytail: excess over the headspace is vented (N4); composition stays volume-weighted
        atmosphere.volume_ml = pos.headspace_ml or 0.0
        samples_in, samples_out = await self.commit(
            sample_ops.merge(drawn, added),
            action_uuid=action.action_uuid if action else None,
            experiment_uuid=action.experiment_uuid if action else None,
        )
        await self.custom_replace_sample(custom=custom, sample=samples_out[-1])
        return ErrorCodes.none, samples_in, samples_out
```

Run:

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_gas_position.py helao/deploy/hte/tests/test_archive_combine.py -q
```

Expected: PASS. Then commit:

```bash
"$JOB/run.sh" black helao/deploy/hte/servers/sample/archive_driver.py helao/deploy/hte/tests/test_archive_gas_position.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/sample/archive_driver.py tests/test_archive_gas_position.py
git -C "$H" commit -m "feat(sample): gas positions; static atmospheres mix, flowing streams refuse additions"
```

---

### Task 8: Sample server — deprecation shim, `db_get_sample`, `db_lineage`, `also_custom`

**Files:**
- Modify: `helao/deploy/hte/servers/sample/sample_server.py`:
  - imports
  - add a module-level `_warn_ignored_flags`
  - in `archive_custom_query_sample` (:603-632), add the `also_custom` param
  - in `archive_custom_add_liquid`/`_gas`, call the warning
  - add the actions `db_get_sample` and `db_lineage` after `db_get_samples`
- Modify: `helao/deploy/hte/servers/sample/archive_driver.py` (add `custom_query_samples` after `custom_query_sample` :903-919)
- Modify: `helao/deploy/hte/tests/checklists/_additions.json`, `helao/deploy/hte/tests/checklists/_param_additions.json`
- Test: `helao/deploy/hte/tests/test_sample_server_lineage.py`

**Interfaces:**
- Produces:
  - `sample_server._warn_ignored_flags(params: dict) -> bool`
  - `Archive.custom_query_samples(customs: list[str]) -> tuple[ErrorCodes, list]`
  - actions `/SAMPLE/db_get_sample(label: str)` (output `_fast_samples_in`) and `/SAMPLE/db_lineage(label: str)` (outputs `lineage: list[str]`, `lineage_partial: bool`)
  - `archive_custom_query_sample(custom, also_custom: Optional[str] = None)`

- [ ] **Step 1: Write the failing test**

```python
"""Sample-server lineage surface: flag shim, multi-position query."""

import asyncio

from helao.core.error import ErrorCodes
from helao.core.models.sample import NoneSample
from helao.deploy.hte.servers.sample import sample_server
from helao.deploy.hte.tests.sample_fakes import FakeDB, gas, liquid, make_archive, persist


def test_old_flags_warn_once(caplog):
    sample_server._WARNED.clear()
    assert sample_server._warn_ignored_flags({"combine_liquids": True}) is True
    assert sample_server._warn_ignored_flags({"dilute_liquids": False}) is False
    sample_server._WARNED.clear()
    assert sample_server._warn_ignored_flags({"combine_liquids": False, "dilute_liquids": True}) is False


def test_query_samples_appends_second_position_and_skips_empty():
    db = FakeDB()
    cell = persist(db, liquid(1.0, {"NaCl": 1.0}))
    stream = persist(db, gas(0.0, {"CO2": 1.0}))
    archive = make_archive(
        db, {"cell1_we": ("cell", cell), "cell1_gas": ("reservoir", stream), "x": ("cell", NoneSample())}
    )
    error, samples = asyncio.run(archive.custom_query_samples(["cell1_we", "cell1_gas", "x"]))
    assert error == ErrorCodes.none
    assert [s.global_label for s in samples] == [cell.global_label, stream.global_label]
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_sample_server_lineage.py -q`
Expected: FAIL with `AttributeError: ... '_WARNED'` and `'custom_query_samples'`.

- [ ] **Step 3: Implement**

In `archive_driver.py`, after `custom_query_sample`:

```python
    async def custom_query_samples(self, customs: list[str]) -> tuple[ErrorCodes, list[AnySample]]:
        """DB-refreshed samples at each position in order; empty positions are skipped.

        The error is the first position's (the primary one, e.g. the cell).
        """
        error, samples = ErrorCodes.none, []
        for i, custom in enumerate(customs):
            err, sample = await self.custom_query_sample(custom=custom)
            if i == 0:
                error = err
            if sample.sample_type is not None:
                samples.append(sample)
        return error, samples
```

In `sample_server.py`:
- add `from helao.core.error import ErrorCodes` to the imports;
- after the `LOGGER = ...` line add:

```python
_WARNED: set = set()
# Defaults of the pre-lineage flags; any other value was a behaviour request.
_FLAG_DEFAULTS = {
    "combine_liquids": False,
    "dilute_liquids": True,
    "combine_gases": False,
    "dilute_gases": True,
}


def _warn_ignored_flags(params: dict) -> bool:
    """Log once per process that combine/dilute flags are ignored (lineage spec).

    Returns True when this call logged. Experiments restored from queues.pck may
    still carry the flags, so the routes keep accepting them.
    """
    sent = [k for k, d in _FLAG_DEFAULTS.items() if k in params and params[k] != d]
    if not sent or _WARNED:
        return False
    _WARNED.add(True)
    LOGGER.warning(
        f"{', '.join(sent)} ignored: additions follow the sample lineage rules "
        "(same type mixes, other type assembles); remove the flags from the experiment"
    )
    return True
```

- In `archive_custom_add_liquid` and `archive_custom_add_gas`, right after `active = await ctx.begin(...)`, add `_warn_ignored_flags(active.action.action_params)`. Update the param docstrings to read `Deprecated, ignored (sample lineage rules).`
- In `archive_custom_query_sample`, add the parameter `also_custom: Optional[str] = None,` after `custom`. Docstring line: `also_custom: A second position whose sample (if any) is appended, e.g. the gas stream ``cell1_gas``.`. Replace its driver call and outputs with:

```python
        customs = [active.action.action_params["custom"]]
        if active.action.action_params.get("also_custom"):
            customs.append(active.action.action_params["also_custom"])
        error_code, samples = await app.driver.custom_query_samples(customs)
        sample = samples[0] if samples else NoneSample()
        active.action.error_code = error_code
        await active.append_sample(samples=samples or [sample], IO="in")
        datadict = {"sample": sample.as_dict(), "error_code": error_code}
        active.set_output(_fast_samples_in=[s.as_dict() for s in samples or [sample]])
```

Keep its `enqueue_data_nowait`/`finish` tail.

- After `db_get_samples`, add:

```python
    @app.action()
    async def db_get_sample(ctx: ActionContext, label: str = ""):
        """Look up one sample by global label (type from its ``__<type>__`` segment).

        Returns:
            The finished action dictionary; the sample is mirrored into
            ``action_output['_fast_samples_in']``. Unknown label: ``no_sample``.
        """
        active = await ctx.begin()
        sample = await app.driver.unified_db.get_sample(active.action.action_params["label"])
        if sample is None:
            active.action.error_code = ErrorCodes.no_sample
        else:
            await active.append_sample(samples=[sample], IO="in")
            active.set_output(_fast_samples_in=[sample.as_dict()])
        datadict = {"label": label, "sample": None if sample is None else sample.as_dict()}
        datamodel = DataModel(data={active.base.dflt_file_conn_key(): datadict})
        active.enqueue_data_nowait(datamodel, action=active.action)
        finished_action = await active.finish()
        return finished_action.as_dict()

    @app.action()
    async def db_lineage(ctx: ActionContext, label: str = ""):
        """Walk ``parent_sample_label`` from ``label`` to a root on this host.

        Returns:
            The finished action dictionary; ``action_output['lineage']`` lists
            labels newest first and ``lineage_partial`` is True when a parent
            is not in this host's database.
        """
        active = await ctx.begin()
        chain, partial = await app.driver.unified_db.lineage(active.action.action_params["label"])
        active.set_output(
            lineage=[s.get_global_label() for s in chain], lineage_partial=partial
        )
        datadict = {"label": label, "lineage": [s.as_dict() for s in chain], "partial": partial}
        datamodel = DataModel(data={active.base.dflt_file_conn_key(): datadict})
        active.enqueue_data_nowait(datamodel, action=active.action)
        finished_action = await active.finish()
        return finished_action.as_dict()
```

- Gate entries:
  - Append these to the list in `tests/checklists/_additions.json`:

```json
  {"module": "sample_server.py", "path": "/SAMPLE/db_get_sample", "method": "post", "date": "2026-12-15", "why": "look up one sample by global label for experiments and notebooks (sample lineage spec §4)"},
  {"module": "sample_server.py", "path": "/SAMPLE/db_lineage", "method": "post", "date": "2026-12-15", "why": "walk parent_sample_label to a root (sample lineage spec §4)"}
```

  - Append this to `_param_additions.json`:

```json
  {"module": "sample_server.py", "path": "/SAMPLE/archive_custom_query_sample", "method": "post", "params": {"also_custom": {"annotation": "Optional[str]", "default": "None"}}, "date": "2026-12-15", "why": "lets CA/MS actions take the gas stream at cell1_gas into samples_in next to the cell (sample lineage spec §5, rule 9). Defaults to the previous single-position query."}
```

- [ ] **Step 4: Run the tests and the route gate**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_sample_server_lineage.py helao/deploy/hte/tests/test_route_checklist.py -q
"$JOB/run.sh" python -m pytest harness/tests/test_freeze.py -q -k hte
```

Expected: PASS, apart from any test listed in `baseline.fail`.

- [ ] **Step 5: Commit**

```bash
"$JOB/run.sh" black helao/deploy/hte/servers/sample/sample_server.py helao/deploy/hte/servers/sample/archive_driver.py helao/deploy/hte/tests/test_sample_server_lineage.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/sample/sample_server.py servers/sample/archive_driver.py tests/test_sample_server_lineage.py tests/checklists/_additions.json tests/checklists/_param_additions.json
git -C "$H" commit -m "feat(sample): db_get_sample, db_lineage, also_custom query, ignored-flag warning"
```

---

### Task 9: PAL — one `transfer` per step; dilution fields and routes removed

**Files:**
- Modify (parent): `helao/hexagon/domain/sample_state.py`, `helao/hexagon/adapters/shared/sample_state.py`
- Modify (hte):
  - `servers/sample/archive_driver.py`: add `transfer_positions`, `_position_sample` and `_write_position`
  - `servers/sample/sample_server.py`: add the private `/transfer` route
  - `servers/pal/sample_shim.py`: `tray_update_position` :270-292, `custom_update_position` :309-325, add `transfer`
  - `servers/pal/models.py`: :112-131
  - `servers/pal/pal_reconciliation.py`:
    - imports :41
    - `_check_source` :336-346
    - the dilute appends at :438-439, 581-589, 643-648, 695-696 and 867-868
    - the log block :971-980
    - delete `_update_archive_helper` :1059-1143 and `_update_sample_volume` :1145-1179
    - rewrite `reconcile_after_trigger` :1181-1336
  - `servers/pal/pal_driver.py`: call :569; delete the commented methods :1296-1340
  - `servers/pal/pal_server.py`: delete `PAL_dilute` ~:895-946 and `PAL_autodilute` ~:947-990 (Step 8)
  - `tests/checklists/_additions.json`; `tests/checklists/pal_server.json`, `tests/checklists/sample_server.json` and `tests/test_route_checklist.py` (D1 retirement, Step 8)
  - `tests/test_low_w3_hte_fixes.py` (delete the PAL_dilute test)
- Test:
  - `helao/deploy/hte/servers/pal/tests/test_pal_reconciliation.py`
  - `helao/deploy/hte/tests/test_pal_golden_master.py`
  - `helao/deploy/hte/tests/test_archive_commit.py` (append the cell-aliquot test)

**Interfaces:**
- Produces:
  - `SampleStateProtocol.transfer(source: dict, dest: dict, volume_ml: float, kind: Optional[str] = None, action_uuid: Any = None, timecode: Optional[int] = None) -> tuple[ErrorCodes, list, list]`. `source`/`dest` are `{"position", "tray", "slot", "vial"}`.
  - `Archive.transfer_positions(source, dest, volume_ml, kind=None, action_uuid=None, experiment_uuid=None, timecode=None)`
  - `PalReconciliation.reconcile_after_trigger(palaction, action_uuid=None, kind=None)`
  - `PalAction` without `dilute`/`dilute_type`

- [ ] **Step 1: Write the failing tests**

Append to `helao/deploy/hte/tests/test_archive_commit.py` (spec §4: "PAL reconciliation test for a cell aliquot"):

```python
def test_transfer_positions_cell_aliquot_to_empty_position():
    db = FakeDB()
    l1 = persist(db, liquid(10.0, {"NaCl": 1.0}))
    a1 = persist(
        db, AssemblySample(parts=[SolidSample(plate_id=5, sample_no=7), l1], sample_position="cell1_we")
    )
    archive = make_archive(db, {"cell1_we": ("cell", a1), "vial": ("cell", NoneSample())})
    error, samples_in, samples_out = asyncio.run(
        archive.transfer_positions(
            source={"position": "cell1_we"}, dest={"position": "vial"},
            volume_ml=1.0, kind="liquid", action_uuid=UUID(int=3),
        )
    )
    assert error.value == "none"
    assert [s.global_label for s in samples_in] == [a1.global_label]
    rest, a2, aliquot = samples_out
    assert archive.positions.customs_dict["cell1_we"].sample.global_label == a2.global_label
    vial = archive.positions.customs_dict["vial"].sample
    assert vial.global_label == aliquot.global_label and vial.volume_ml == 1.0
    assert aliquot.parent_sample_label == a1.global_label
    assert rest.volume_ml == 9.0


def test_transfer_positions_overdraw_is_not_available():
    db = FakeDB()
    src = persist(db, liquid(0.5, {"NaCl": 1.0}))
    archive = make_archive(db, {"res": ("cell", src), "vial": ("cell", NoneSample())})
    error, _, _ = asyncio.run(
        archive.transfer_positions(source={"position": "res"}, dest={"position": "vial"}, volume_ml=1.0)
    )
    assert error.value == "not_available"
```

In `servers/pal/tests/test_pal_reconciliation.py`:
- (a) add to `FakeSampleState.__init__`: `self.transfer_calls = []` and `self.transfer_result = None`. Add the method:

```python
    async def transfer(self, source=None, dest=None, volume_ml=0.0, kind=None, action_uuid=None, timecode=None):
        self.transfer_calls.append((source, dest, volume_ml, kind, action_uuid, timecode))
        if self.transfer_result is not None:
            return self.transfer_result
        return ErrorCodes.none, [_liquid("src_in")], [_liquid("new_out")]
```

- (b) delete `assert run.dilute == [False]` (:247) and `assert run.dilute[-1] is True` (:460);
- (c) delete the `_update_sample_volume` and `_update_archive_helper` tests (:796-925 and :1028-end-of-that-test). Drop the `dilute=`/`dilute_type=` kwargs from the `_palaction` helper (:763-788);
- (d) replace the three `test_reconcile_after_trigger_*` tests with:

```python
def test_reconcile_after_trigger_is_one_transfer():
    async def _run():
        state = FakeSampleState()
        recon = PalReconciliation(sample_state=state, cams=None)
        palaction = _palaction(source_position="tray", dest_position="cell1_we")
        palaction.source.tray, palaction.source.slot, palaction.source.vial = 1, 2, 3
        palaction.samples_in_delta_vol_ml = [-0.25]
        palaction.continue_time = 42
        error, abort, s_in, s_out = await recon.reconcile_after_trigger(
            palaction, action_uuid="u1", kind="liquid"
        )
        assert (error, abort) == (ErrorCodes.none, False)
        assert state.transfer_calls == [
            (
                {"position": "tray", "tray": 1, "slot": 2, "vial": 3},
                {"position": "cell1_we", "tray": None, "slot": None, "vial": None},
                0.25, "liquid", "u1", 42,
            )
        ]
        assert [s.global_label for s in s_in] == ["src_in"]
        assert [s.global_label for s in palaction.samples_out] == ["new_out"]

    asyncio.run(_run())


def test_reconcile_after_trigger_aborts_on_refused_transfer():
    async def _run():
        state = FakeSampleState()
        state.transfer_result = (ErrorCodes.not_available, [], [])
        recon = PalReconciliation(sample_state=state, cams=None)
        palaction = _palaction(source_position="cell1_we", dest_position="cell2")
        palaction.samples_in_delta_vol_ml = [-1.0]
        assert await recon.reconcile_after_trigger(palaction) == (ErrorCodes.not_available, True, [], [])

    asyncio.run(_run())


def test_old_client_dilute_fields_are_ignored():
    pa = PalAction.model_validate({"dilute": [True], "dilute_type": ["liquid"]})
    assert not hasattr(pa, "dilute")
```

If `_palaction(...)` requires keyword arguments for the initial samples, pass the ones the existing helper requires (read its signature at :755-790), with empty lists.

In `tests/test_pal_golden_master.py`:
- add this method to `RecordingShim`, importing `LiquidSample`/`ErrorCodes` if missing:

```python
    async def transfer(self, source=None, dest=None, volume_ml=0.0, kind=None, action_uuid=None, timecode=None, *a, **k):
        self._maybe_raise("transfer")
        n = next(self.ref_counter)
        src = LiquidSample(global_label=f"canned__src__{n}", sample_no=n, machine_name="test")
        out = LiquidSample(global_label=f"canned__liquid__{n}", sample_no=n, volume_ml=volume_ml, machine_name="test")
        self.db[out.global_label] = deepcopy(out)
        self._log("transfer", source=source, dest=dest, volume_ml=volume_ml, kind=kind)
        return ErrorCodes.none, [src], [out]
```

- change scenario g's `raise_on=("unified_db.update_samples", 1)` (:982) to `raise_on=("transfer", 1)`.

- [ ] **Step 2: Run them and confirm they fail**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/servers/pal/tests/test_pal_reconciliation.py helao/deploy/hte/tests/test_archive_commit.py -q
```

Expected: FAIL. `reconcile_after_trigger` has no `kind` parameter, `transfer_positions` is missing, and the `PalAction` fields still exist.

- [ ] **Step 3: Implement the parent port (commit in `$W`)**

In `helao/hexagon/domain/sample_state.py`:
- remove `dilute: bool = False,` from `tray_update_position` and `custom_update_position`;
- add under `# -- sample creation --`:

```python
    async def transfer(
        self,
        source: dict,
        dest: dict,
        volume_ml: float,
        kind: Optional[str] = None,
        action_uuid: Any = None,
        timecode: Optional[int] = None,
    ) -> tuple[ErrorCodes, list, list]: ...
```

In `helao/hexagon/adapters/shared/sample_state.py`:
- drop `dilute` from both update methods and their shim calls;
- add:

```python
    async def transfer(
        self,
        source: dict,
        dest: dict,
        volume_ml: float,
        kind: Optional[str] = None,
        action_uuid: Any = None,
        timecode: Optional[int] = None,
    ) -> tuple[ErrorCodes, list, list]:
        return await self._shim.transfer(
            source=source, dest=dest, volume_ml=volume_ml, kind=kind,
            action_uuid=action_uuid, timecode=timecode,
        )
```

Then:

```bash
"$JOB/run.sh" python -m pytest helao/hexagon/tests/test_adapters_misc.py -q
"$JOB/run.sh" black helao/hexagon/domain/sample_state.py helao/hexagon/adapters/shared/sample_state.py
git -C "$W" add helao/hexagon/domain/sample_state.py helao/hexagon/adapters/shared/sample_state.py
git -C "$W" commit -m "feat(ports): SampleStatePort.transfer; drop dilute from update methods"
```

- [ ] **Step 4: Implement on the hte side**

`archive_driver.py`, after `commit`:

```python
    async def _position_sample(self, ref: dict):
        """DB-refreshed sample at a PAL position ref, or None when empty."""
        if ref.get("position") == "tray":
            _, sample = await self.tray_query_sample(
                tray=ref.get("tray"), slot=ref.get("slot"), vial=ref.get("vial")
            )
        else:
            _, sample = await self.custom_query_sample(custom=ref.get("position"))
        if sample.sample_type is None:
            return None
        fresh = await self.unified_db.get_samples(samples=[sample])
        return fresh[0] if fresh else None

    async def _write_position(self, ref: dict, sample) -> bool:
        if ref.get("position") == "tray":
            return await self.tray_update_position(
                tray=ref.get("tray"), slot=ref.get("slot"), vial=ref.get("vial"), sample=sample
            )
        ok, _ = await self.custom_update_position(custom=ref.get("position"), sample=sample)
        return ok

    async def transfer_positions(
        self,
        source: dict,
        dest: dict,
        volume_ml: float,
        kind: Optional[str] = None,
        action_uuid=None,
        experiment_uuid=None,
        timecode: Optional[int] = None,
    ) -> tuple[ErrorCodes, list[AnySample], list[AnySample]]:
        """One PAL step: ``transfer`` from the sample at ``source`` into ``dest``.

        Persists through :meth:`commit` and writes both positions back. A
        waste/injector dest destroys what it receives.
        """
        src = await self._position_sample(source)
        if src is None:
            return ErrorCodes.no_sample, [], []
        dst = await self._position_sample(dest)
        try:
            aliquot, drawn = sample_ops.draw(src, volume_ml, kind=kind)
            added = sample_ops.combine(dst, aliquot)
        except ValueError as e:
            LOGGER.error(f"PAL transfer refused: {e}")
            return ErrorCodes.not_available, [], []
        for s in drawn.samples_out:
            s.sample_position = src.sample_position
        for s in added.samples_out:
            s.sample_position = dest.get("position")
        if dest.get("position") != "tray" and self.custom_is_destroyed(custom=dest.get("position")):
            for s in added.samples_out:
                s.destroy_sample()
        samples_in, samples_out = await self.commit(
            sample_ops.merge(drawn, added),
            action_uuid=action_uuid,
            experiment_uuid=experiment_uuid,
            timecode=timecode,
        )
        n_src = len(drawn.samples_out)
        new_src = samples_out[n_src - 1] if n_src else src
        ok = await self._write_position(source, new_src)
        ok = await self._write_position(dest, samples_out[-1]) and ok
        return (ErrorCodes.none if ok else ErrorCodes.not_available), samples_in, samples_out
```

`sample_server.py`:
- add `from uuid import UUID` to the imports;
- after `/update_samples`, add:

```python
    @app.post(f"/transfer", tags=["private"])
    async def transfer(
        source: dict = Body({}, embed=True),
        dest: dict = Body({}, embed=True),
        volume_ml: float = Body(0.0, embed=True),
        kind: Optional[str] = Body(None, embed=True),
        action_uuid: Optional[str] = Body(None, embed=True),
        timecode: Optional[int] = Body(None, embed=True),
    ):
        """One PAL step as a sample_ops transfer; return ``(error, samples_in, samples_out)``."""
        return await app.driver.transfer_positions(
            source=source, dest=dest, volume_ml=volume_ml, kind=kind,
            action_uuid=UUID(action_uuid) if action_uuid else None, timecode=timecode,
        )
```

- append the gate entry `{"module": "sample_server.py", "path": "/transfer", "method": "post", "date": "2026-12-15", "why": "PAL sends each step as one sample_ops transfer instead of get/new/update calls with dilute flags (sample lineage spec §3)"}` to `tests/checklists/_additions.json`.

`sample_shim.py`:
- in `tray_update_position` and `custom_update_position`, delete the `dilute: bool = False,` parameter and the `"dilute": dilute` entry in `params_dict`. Keep `*args, **kwargs`;
- add after `custom_update_position`:

```python
    async def transfer(
        self,
        source: dict,
        dest: dict,
        volume_ml: float,
        kind: Optional[str] = None,
        action_uuid: Any = None,
        timecode: Optional[int] = None,
        *args,
        **kwargs,
    ) -> tuple[ErrorCodes, list, list]:
        """One PAL step on SAMPLE (``/transfer``); returns ``(error, samples_in, samples_out)``."""
        resp = await self._dispatch(
            "transfer",
            json_dict={
                "source": source,
                "dest": dest,
                "volume_ml": volume_ml,
                "kind": kind,
                "action_uuid": str(action_uuid) if action_uuid else None,
                "timecode": timecode,
            },
        )
        return _rehydrate_error(resp[0]), _rehydrate_samples(resp[1]), _rehydrate_samples(resp[2])
```

`models.py`:
- delete the `dilute: list[bool] = ...` and `dilute_type: ...` fields and their docstring lines;
- extend the class docstring: `Unknown keys from older clients (dilute, dilute_type) are ignored.`

`pal_reconciliation.py`:
- delete `from helao.hexagon.domain.sample_volume import update_vol`;
- in `_check_source`, delete the `dilute=[False] * ...` and `dilute_type=[...]` kwargs;
- delete every `microcam.run[-1].dilute.append(...)` and `microcam.run[-1].dilute_type.append(...)` line (`rg -n "dilute" helao/deploy/hte/servers/pal/pal_reconciliation.py` lists them);
- delete the "a quick message if samples will be diluted or not" loop (:971-980);
- delete `_update_archive_helper` and `_update_sample_volume`;
- replace `reconcile_after_trigger` with:

```python
    async def reconcile_after_trigger(
        self,
        palaction: PalAction,
        action_uuid=None,
        kind: Optional[str] = None,
    ) -> tuple[ErrorCodes, bool, list, list]:
        """Record one PAL step after its triggers fired: one ``transfer`` on SAMPLE.

        SAMPLE re-reads both positions, applies ``sample_ops.transfer`` (draw from
        the source, combine into the dest), persists and writes both positions
        back. ``kind`` is the cam's ``sample_out_type`` (which part of a source
        assembly is drawn). Returns ``(error, should_abort, samples_in,
        samples_out)``; a refused transfer aborts the job (the move already
        happened, so later steps would build on a wrong record).
        """
        volume_ml = (
            -palaction.samples_in_delta_vol_ml[0] if palaction.samples_in_delta_vol_ml else 0.0
        )
        error, samples_in, samples_out = await self.sample_state.transfer(
            source=_position_ref(palaction.source),
            dest=_position_ref(palaction.dest),
            volume_ml=volume_ml,
            kind=kind,
            action_uuid=action_uuid,
            timecode=palaction.continue_time,
        )
        if error != ErrorCodes.none:
            LOGGER.error(f"PAL transfer not recorded: {error}")
            return error, True, [], []
        palaction.samples_in = samples_in
        palaction.samples_out = samples_out
        return (
            ErrorCodes.none,
            False,
            [deepcopy(s) for s in samples_in],
            [deepcopy(s) for s in samples_out],
        )
```

- add the module-level helper above the class:

```python
def _position_ref(pos: Optional[PALposition]) -> dict:
    """The position fields SAMPLE needs to find a sample."""
    if pos is None:
        return {}
    return {"position": pos.position, "tray": pos.tray, "slot": pos.slot, "vial": pos.vial}
```

- update the module docstring's "post-trigger sample-pipeline" sentence to say the pipeline is now one `transfer` on SAMPLE.

`pal_driver.py`:
- at the `reconcile_after_trigger(` call (:569), add `kind=microcam.cam.sample_out_type,`. Check that the loop variable is named `microcam` at that point (`sed -n 520,570p`); if it is named differently, use that name;
- delete the commented-out `method_dilute`/`method_autodilute` block (:1296-1340);
- leave the `PAL_dilute`/`PAL_autodilute` routes for Step 8, which deletes them after the consumer search (D1).

- [ ] **Step 5: Run the tests and confirm they pass**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/servers/pal/tests/test_pal_reconciliation.py helao/deploy/hte/tests/test_archive_commit.py helao/deploy/hte/tests/test_pal_golden_master.py helao/deploy/hte/tests/test_route_checklist.py -q
"$JOB/run.sh" python run_tests.py --filter pal
```

Expected: PASS. `test_low_w3_hte_fixes.py::test_pal_dilute_endpoints_return_a_clear_error` still passes here; Step 8 removes the routes and that test together.

- [ ] **Step 6: Commit (hte)**

```bash
"$JOB/run.sh" black helao/deploy/hte/servers/sample/archive_driver.py helao/deploy/hte/servers/sample/sample_server.py helao/deploy/hte/servers/pal/sample_shim.py helao/deploy/hte/servers/pal/models.py helao/deploy/hte/servers/pal/pal_reconciliation.py helao/deploy/hte/servers/pal/pal_driver.py helao/deploy/hte/servers/pal/tests/test_pal_reconciliation.py helao/deploy/hte/tests/test_pal_golden_master.py helao/deploy/hte/tests/test_archive_commit.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/sample/archive_driver.py servers/sample/sample_server.py servers/pal/sample_shim.py servers/pal/models.py servers/pal/pal_reconciliation.py servers/pal/pal_driver.py servers/pal/tests/test_pal_reconciliation.py tests/test_pal_golden_master.py tests/test_archive_commit.py tests/checklists/_additions.json
git -C "$H" commit -m "feat(pal): one sample_ops transfer per PAL step; drop dilute/dilute_type"
```

- [ ] **Step 7: Route retirement (D1). Search for consumers first; stop on any hit**

Run the search. It spans every repo in the worktree, including private deployments, configs, sequences, runners, notebooks and tests:

```bash
cd "$W"
rg -uu -n --no-heading -g '!**/tests/checklists/**' -g '!**/.superpowers/**' -g '!docs/superpowers/**' \
  -e 'PAL_dilute' -e 'PAL_autodilute' \
  -e '"(dilute|autodilute)"\s*:' -e '^\s*(dilute|autodilute):' \
  -e 'new_ref_samples' -e 'combine_liquids' -e 'combine_gases' \
  -e 'update_position[^\n]*dilute' \
  helao harness *.py \
  | tee "$JOB/d1_consumers.txt" | cut -d: -f1 | sort | uniq -c
```

Classify every hit in `$JOB/d1_consumers.txt` (that file is untracked and outside the repo). Allowed hits:
- the definitions being removed: the two `pal_server.py` routes and their cam blocks; the two `sample_server.py` private routes' `dilute` params; the `/new_ref_samples` combine params;
- `test_low_w3_hte_fixes.py::test_pal_dilute_endpoints_return_a_clear_error`, deleted below;
- the experiment-signature flags kept under D13 (`combine_liquids` in experiment parameters only, never sent to a route);
- the `/new_ref_samples` route itself and its known consumers: `pal_reconciliation.py`, `sample_shim.py`, both `sample_state.py` files, `zmq_rpc.py`, and their tests. These keep the route (N1); only its two combine params go.

**Stop on any other hit.** That includes any private-deployment file, any config that declares a `dilute`/`autodilute` PAL cam, a runner, a notebook, and any caller that sends `dilute=` or `combine_*=` to a route. List the path and line in the task report and escalate. Do not delete the route that hit. The rest of this step applies only to routes with no unexpected consumer.

- [ ] **Step 8: Delete the routes and params, then update the frozen record as an intended change**

1. `servers/pal/pal_server.py`: delete the `PAL_dilute` route (from its decorator through `return` after "PAL_dilute is not implemented by the PAL driver", ~:895-946). Delete the `PAL_autodilute` route the same way (~:947-990). If each sits alone inside an `if "<cam>" in ...cams:` block, delete the whole block.
2. `servers/sample/sample_server.py`:
   - in the private `/tray_update_position` and `/custom_update_position`, delete the `dilute: bool = False` parameter and its comment;
   - in `/new_ref_samples`, delete the `combine_liquids` and `combine_gases` parameters and their docstring lines.
3. `tests/test_low_w3_hte_fixes.py`: delete `test_pal_dilute_endpoints_return_a_clear_error` and its `parametrize` decorator.
4. Remove the same entries from the frozen record. This is the second intended retirement; the first was `convert_v1DB` and `get_rcp_plateid`, 2026-10-23. Use a script so the JSON layout is kept:

```bash
"$JOB/run.sh" python - <<'PY'
import json, pathlib
root = pathlib.Path("helao/deploy/hte/tests/checklists")

def edit(name, fn):
    p = root / name
    data = json.loads(p.read_text(encoding="utf-8"))
    p.write_text(json.dumps(fn(data), indent=2) + "\n", encoding="utf-8")

edit("pal_server.json", lambda d: [r for r in d if r["path"] not in ("/PAL/PAL_dilute", "/PAL/PAL_autodilute")])

def sample(d):
    drop = {"/tray_update_position": {"dilute"}, "/custom_update_position": {"dilute"},
            "/new_ref_samples": {"combine_liquids", "combine_gases"}}
    for r in d:
        if r["path"] in drop:
            r["params"] = [p for p in r["params"] if p["name"] not in drop[r["path"]]]
    return d

edit("sample_server.json", sample)
PY
git -C "$H" diff --stat tests/checklists/
```

Expected: only `pal_server.json` and `sample_server.json` change. The diff removes exactly two route objects and four param objects. If `json.dumps` reformats unrelated lines (the diff touches more than those objects), revert with `git -C "$H" checkout -- tests/checklists/` and delete the same objects by hand with the Edit tool instead.

5. `tests/test_route_checklist.py`: change `FROZEN_ACTION_TOTAL = 166` to `FROZEN_ACTION_TOTAL = 164`. Extend the comment above it with: `Two more owner-approved retirements (PAL ``PAL_dilute``, ``PAL_autodilute``, 2026-12-15, sample lineage spec) took 166 down to 164.` `FROZEN_PRIVATE_TOTAL` stays 71, because `/new_ref_samples` stays (N1). If N1 is later ruled "delete", that change lowers it to 70 with the same kind of comment.

Run:

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_route_checklist.py helao/deploy/hte/tests/test_low_w3_hte_fixes.py helao/deploy/hte/servers/pal/tests -q
"$JOB/run.sh" python -m pytest harness/tests/test_freeze.py -q -k hte
```

Expected: PASS. Then commit:

```bash
"$JOB/run.sh" black helao/deploy/hte/servers/pal/pal_server.py helao/deploy/hte/servers/sample/sample_server.py helao/deploy/hte/tests/test_low_w3_hte_fixes.py helao/deploy/hte/tests/test_route_checklist.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/pal/pal_server.py servers/sample/sample_server.py tests/test_low_w3_hte_fixes.py tests/test_route_checklist.py tests/checklists/pal_server.json tests/checklists/sample_server.json
git -C "$H" commit -m "refactor(pal,sample): retire PAL_dilute/PAL_autodilute and dilute/combine route params"
```

---

### Task 10: Experiment helpers — `sample_ref`, `register_stock`, `add_to_cell`

**Files:**
- Modify: `helao/deploy/hte/experiments/samples_exp.py` (imports :14-37; `create_liquid_sample` :42, `create_gas_sample` :101 bodies)
- Test: `helao/deploy/hte/tests/test_samples_exp_helpers.py`

**Interfaces:**
- Produces:
  - `sample_ref(kind: str, source: int | str | dict | BaseModel) -> dict`
  - `register_stock(apm, kind, chemicals: dict[str, float | str | None], volume_ml, supplier=None, lot=None, alicat_gas=None, **fields) -> None`, which emits one `db_new_samples`; `alicat_gas` goes to `etc.alicat_gas`
  - `add_to_cell(apm, kind, source, volume_ml, custom="cell1_we", params: dict | None = None, **add_kwargs) -> None`, which emits one `archive_custom_add_<kind>` with `{custom, source_<kind>_in, volume_ml, **params}`. `add_kwargs` (for example `start_condition`, `to_global_params`) go to `apm.add`.

- [ ] **Step 1: Write the failing test**

```python
"""samples_exp registration helpers (sample lineage spec §3)."""

from socket import gethostname

import pytest

from helao.deploy.hte.experiments import samples_exp as X
from helao.helpers.premodels import Experiment


def _actions(fn, **kw):
    exp = Experiment(experiment_name=fn.__name__, experiment_params={})
    return [a.model_dump(mode="json") for a in fn(exp, **kw)]


def test_sample_ref_forms():
    host = gethostname().lower()
    assert X.sample_ref("liquid", 12) == {"sample_type": "liquid", "machine_name": host, "sample_no": 12}
    assert X.sample_ref("gas", "hte-x__gas__4") == {"sample_type": "gas", "machine_name": "hte-x", "sample_no": 4}
    assert X.sample_ref("liquid", {"sample_no": 3}) == {"sample_no": 3}
    with pytest.raises(ValueError):
        X.sample_ref("liquid", "hte-x__gas__4")


def test_create_gas_sample_registers_one_stock():
    acts = _actions(X.create_gas_sample, chemical=["CO2"], partial_molarity=[1.0], volume_ml=1000.0)
    assert [a["action_name"] for a in acts] == ["db_new_samples"]
    (s,) = acts[0]["action_params"]["fast_samples_in"]
    assert s["sample_type"] == "gas" and s["chemical"] == ["CO2"]
    assert s["partial_molarity"] == [1.0] and s["volume_ml"] == 1000.0


def test_register_stock_stores_alicat_gas_in_etc():
    from helao.helpers.premodels import ActionPlanMaker

    def plan():
        apm = ActionPlanMaker()
        X.register_stock(
            apm, "gas", {"CO2": 0.05, "O2": 0.1, "Ar": 0.85}, 50000.0,
            alicat_gas={"CO2": 5, "O2": 10, "Ar": 85},
        )
        X.register_stock(apm, "gas", {"O2": 1.0}, 50000.0)
        return apm.planned_actions

    acts = [a.model_dump(mode="json") for a in plan()]
    blend, o2 = (a["action_params"]["fast_samples_in"][0] for a in acts)
    assert blend["etc"] == {"alicat_gas": {"CO2": 5, "O2": 10, "Ar": 85}}
    assert o2["etc"] == {}


def test_create_liquid_sample_keeps_strings_and_extra_fields():
    acts = _actions(
        X.create_liquid_sample, chemical=["NaCl", "H2O"], partial_molarity=["0.5", None],
        supplier=["S", "S"], lot_number=["A", "B"], volume_ml=50.0, ph=7.0,
    )
    (s,) = acts[0]["action_params"]["fast_samples_in"]
    assert s["partial_molarity"] == ["0.5", None]
    assert s["lot_number"] == ["A", "B"] and s["ph"] == 7.0
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_samples_exp_helpers.py -q`
Expected: FAIL with `AttributeError: module ... has no attribute 'sample_ref'`.

- [ ] **Step 3: Implement**

In `samples_exp.py` add `from pydantic import BaseModel` to the imports. After the `ORCH_server = ...` line add:

```python
def sample_ref(kind: str, source) -> dict:
    """A sample reference for archive actions from a label, sample_no, dict or model.

    Labels look like ``<machine>__<kind>__<sample_no>``; a bare int is a
    sample_no on this host.
    """
    if isinstance(source, BaseModel):
        source = source.model_dump()
    if isinstance(source, dict):
        return source
    if isinstance(source, str):
        machine, stype, no = source.split("__")
        if stype != kind:
            raise ValueError(f"{source} is not a {kind} sample")
        return {"sample_type": kind, "machine_name": machine, "sample_no": int(no)}
    return {"sample_type": kind, "machine_name": gethostname().lower(), "sample_no": int(source)}


def register_stock(
    apm, kind: str, chemicals: dict, volume_ml: float, supplier=None, lot=None, alicat_gas=None, **fields
) -> None:
    """Queue one ``db_new_samples`` for a reservoir or cylinder.

    ``chemicals`` maps name -> final concentration (mol/L for liquid, mole
    fraction for gas) or None (present, unknown). ``supplier``/``lot`` are one
    string for every chemical or a list per chemical. ``alicat_gas`` (gas
    cylinders) is the Alicat gas-table entry an MFC must select for this
    cylinder: a short name, or a ``{gas: percent}`` blend; it is stored in
    ``etc.alicat_gas``. Extra model fields (``ph``, ``electrolyte``,
    ``comment``, ``source``...) pass through.
    """
    if alicat_gas is not None:
        fields["etc"] = {**fields.get("etc", {}), "alicat_gas": alicat_gas}
    names = list(chemicals)

    def per(v):
        return [v if v is not None else ""] * len(names) if v is None or isinstance(v, str) else list(v)

    model = {"liquid": LiquidSample, "gas": GasSample}[kind]
    sample = model.model_validate(
        {
            "machine_name": gethostname().lower(),
            "volume_ml": volume_ml,
            "chemical": names,
            "partial_molarity": [chemicals[n] for n in names],
            "supplier": per(supplier),
            "lot_number": per(lot),
            **fields,
        }
    )
    apm.add(SAMPLE_server, "db_new_samples", {"fast_samples_in": [sample]})


def add_to_cell(apm, kind: str, source, volume_ml: float, custom: str = "cell1_we", params: Optional[dict] = None, **add_kwargs) -> None:
    """Queue one ``archive_custom_add_<kind>`` of ``volume_ml`` from ``source`` into ``custom``.

    ``source`` is a label, a sample_no on this host, or a sample dict/model.
    ``params`` adds action params (e.g. ``allow_empty``); ``add_kwargs`` go to
    ``apm.add`` (e.g. ``start_condition``, ``to_global_params``).
    """
    key = {"liquid": "source_liquid_in", "gas": "source_gas_in"}[kind]
    apm.add(
        SAMPLE_server,
        f"archive_custom_add_{kind}",
        {"custom": custom, key: sample_ref(kind, source), "volume_ml": volume_ml, **(params or {})},
        **add_kwargs,
    )
```

Keep the signatures and docstrings of `create_liquid_sample` and `create_gas_sample`. Replace their bodies with the following and add to each docstring: `Wrapper over :func:`register_stock`; duplicate chemical names collapse.`

```python
    apm = ActionPlanMaker()
    register_stock(
        apm, "liquid", dict(zip(chemical, partial_molarity)), volume_ml,
        supplier=supplier, lot=lot_number, source=source, ph=ph,
        electrolyte=electrolyte_name, prep_date=prep_date, comment=comment,
    )
    return apm.planned_actions
```

For `create_gas_sample`, use `"gas"` and drop `ph`/`electrolyte`. `create_assembly_sample` stays as it is: its `db_new_samples` now goes through `sample_ops.assemble` on the server (Task 7).

- [ ] **Step 4: Run the test and confirm it passes**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_samples_exp_helpers.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
"$JOB/run.sh" black helao/deploy/hte/experiments/samples_exp.py helao/deploy/hte/tests/test_samples_exp_helpers.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add experiments/samples_exp.py tests/test_samples_exp_helpers.py
git -C "$H" commit -m "feat(experiments): register_stock and add_to_cell helpers"
```

---

### Task 11: Migrate hte experiment call sites

**Files:**
- Modify:
  - `helao/deploy/hte/experiments/ADSS_exp.py`: ADSS_sub_load_liquid ~:250, ADSS_sub_load_liquid_only ~:298, ADSS_sub_PAL_load_gas ~:355, ADSS_sub_load ~:477 and ~:492, `_adss_insert_electrolyte` ~:1409, ADSS_sub_add_liquid ~:1584, ADSS_sub_transfer_liquid_in ~:2538
  - `helao/deploy/hte/experiments/ANEC_exp.py`: ANEC_sub_flush_fill_cell ~:313
  - `helao/deploy/hte/experiments/CLAD_exp.py`: CLAD_sub_load_sample ~:159 and ~:174, CLAD_sub_reference_setup ~:420
  - `helao/deploy/hte/experiments/CSIL_exp.py`: CCSI_sub_load_liquid ~:167, CCSI_sub_co2maintainconcentration ~:1101
  - `helao/deploy/hte/experiments/ECHE_exp.py`: ECHE_sub_add_liquid ~:112
  - `helao/deploy/hte/experiments/ECMS_exp.py`: `_ecms_add_liquid` :237-249 and its callers :264, :309, :1188
  - `helao/deploy/hte/sequences/ADSS_seq.py`: ~:3990
- Test: `helao/deploy/hte/tests/test_samples_exp_helpers.py` (append)

**Interfaces:**
- Consumes: `add_to_cell`, `sample_ref` (Task 10).

Transformation recipes. Apply the one matching each site; line numbers are approximate, so locate each site by function name.

**Shape A/B/C/E**: an `apm.add(SAMPLE_server, "archive_custom_add_<kind>", {...})` whose source is a literal sample. Before:

```python
    apm.add(
        SAMPLE_server,
        "archive_custom_add_liquid",
        {
            "custom": liquid_custom_position,
            "source_liquid_in": LiquidSample.model_validate(
                {"sample_no": liquid_sample_no, "machine_name": gethostname()}
            ).model_dump(),
            "volume_ml": volume_ul_cell_liquid / 1000,
            "combine_liquids": combine_liquids,
            "dilute_liquids": dilute_liquids,
        },
        start_condition=ActionStartCondition.wait_for_orch,
    )
```

After:

```python
    add_to_cell(
        apm,
        "liquid",
        liquid_sample_no,
        volume_ul_cell_liquid / 1000,
        liquid_custom_position,
        start_condition=ActionStartCondition.wait_for_orch,
    )
```

- Extra action keys such as ECHE's `"reservoir_bubbler_gas": ...` or ANEC's `"allow_empty": True` go in `params={...}`.
- A source that is already a model or dict (ANEC passes a `LiquidSample` object with `global_label`) is passed as is.
- A gas site uses `"gas"` and its `GasSample(...)` sample_no.
- Add `from helao.deploy.hte.experiments.samples_exp import add_to_cell` to each file's imports. Remove `LiquidSample`/`GasSample` imports only if they become unused (check with `rg -n "LiquidSample|GasSample" <file>`).

**Shape D/F**: the source or volume comes from global params (`from_global_act_params` or `_fast_samples_in`). Keep the `apm.add`. Delete only the `"combine_*"`/`"dilute_*"` keys.

**Experiment signatures (D13):**
- Keep parameters named `combine_liquids`, `dilute_liquids`, `combine_True_False`, `water_True_False` (and any other flag parameter) in the function signature.
- Change their docstring line to `Deprecated, ignored: additions follow the sample lineage rules.`
- Do not forward them anywhere.

**ECMS:** replace `_ecms_add_liquid` with:

```python
def _ecms_add_liquid(apm, sample_no, volume_ul):
    """Record `volume_ul` of reservoir liquid `sample_no` as added to the cell."""
    add_to_cell(apm, "liquid", sample_no, volume_ul / 1000, "cell1_we")
```

Then drop the combine/dilute arguments at its call sites (`ECMS_sub_load_liquid` passes `combine_True_False`, `water_True_False`; those stay in its signature, ignored).

**ADSS_seq ~:3990:** delete the `"combine_liquids": True` entry from the experiment-params dict. The experiment ignores it now.

- [ ] **Step 1: Append the failing test**

```python
from helao.deploy.hte.experiments import ECMS_exp as E


def test_ecms_load_liquid_uses_helper_without_flags():
    acts = _actions(E.ECMS_sub_load_liquid, reservoir_liquid_sample_no=2, volume_ul_cell_liquid=600)
    add = [a for a in acts if a["action_name"] == "archive_custom_add_liquid"]
    assert len(add) == 1
    p = add[0]["action_params"]
    assert set(p) == {"custom", "source_liquid_in", "volume_ml"}
    assert p["source_liquid_in"]["sample_no"] == 2 and p["volume_ml"] == 0.6


def test_no_experiment_or_sequence_sends_dilute_or_combine_keys():
    import pathlib, re

    root = pathlib.Path(X.__file__).resolve().parents[1]
    pat = re.compile(r"[\"'](combine|dilute)_(liquids|gases)[\"']\s*:")
    hits = [
        f"{p.name}:{i}"
        for d in ("experiments", "sequences")
        for p in sorted((root / d).glob("*.py"))
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if pat.search(line)
    ]
    assert hits == []
```

If `ECMS_sub_load_liquid`'s parameter names differ, read its signature (`rg -n "def ECMS_sub_load_liquid" -A8`) and use the real names. The expected values stay: sample_no 2, 0.6 mL.

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_samples_exp_helpers.py -q`
Expected: FAIL. The key scan lists hits in ADSS/ANEC/CLAD/CSIL/ECHE/ECMS, and the ECMS params still carry the flags.

- [ ] **Step 3: Apply the recipes at every site listed under Files.**

- [ ] **Step 4: Run the tests and the hte sweep**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_samples_exp_helpers.py -q
"$JOB/run.sh" python run_tests.py --filter helao/deploy/hte
```

Expected: PASS, and no new FAIL compared with `baseline.fail`. Experiment-library tests that assert the old dicts are updated to the new param sets; record each such change in the task report.

- [ ] **Step 5: Commit**

```bash
"$JOB/run.sh" black helao/deploy/hte/experiments/ADSS_exp.py helao/deploy/hte/experiments/ANEC_exp.py helao/deploy/hte/experiments/CLAD_exp.py helao/deploy/hte/experiments/CSIL_exp.py helao/deploy/hte/experiments/ECHE_exp.py helao/deploy/hte/experiments/ECMS_exp.py helao/deploy/hte/sequences/ADSS_seq.py helao/deploy/hte/tests/test_samples_exp_helpers.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add experiments/ADSS_exp.py experiments/ANEC_exp.py experiments/CLAD_exp.py experiments/CSIL_exp.py experiments/ECHE_exp.py experiments/ECMS_exp.py sequences/ADSS_seq.py tests/test_samples_exp_helpers.py
git -C "$H" commit -m "refactor(experiments): additions via add_to_cell; drop dilute/combine keys"
```

---

### Task 12: `archive_flow` — stream samples on SAMPLE; Alicat gas checks; ambient air

**Files:**
- Modify: `helao/deploy/hte/servers/sample/archive_driver.py`. Add the module-level `_norm_gas`, `alicat_gas_for`, `gas_matches` and `cylinder_role`; add the methods `_mfc_devices`, `mfc_gas` and `flow`.
- Modify: `helao/deploy/hte/servers/sample/sample_server.py` (add the actions `archive_flow` and `archive_mfc_gas`)
- Modify: `helao/deploy/hte/tests/checklists/_additions.json`
- Test: `helao/deploy/hte/tests/test_archive_flow.py`

**Interfaces:**
- Consumes: `sample_ops.stream`, `ambient`, `as_fraction`; `Archive.commit`; `Custom.headspace_ml` (Task 7).
- Produces:
  - `alicat_gas_for(cylinder) -> str | dict`: `etc.alicat_gas` if set, else the single chemical. A multi-chemical cylinder without `alicat_gas` raises `ValueError`.
  - `gas_matches(readback: str, expected: str | dict) -> bool`. Matching is case-insensitive and uses aliases. A dict (blend) matches a readback starting with `helao` (N3).
  - `cylinder_role(cylinder) -> str`: `"calmix"` for a blend; otherwise the normalized single chemical, e.g. `"o2"`.
  - `Archive.mfc_gas(custom, gas_readback=None, role=None) -> tuple[GasSample, str | dict]`. It raises `ValueError` on a missing cylinder, a wrong role or a readback mismatch.
  - `Archive.flow(position="cell1_gas", flows=None, reset=False, ambient=None, gas_readback=None, action=None) -> tuple[ErrorCodes, list, list]`
  - action `/SAMPLE/archive_flow(position, flows, reset, ambient, gas_readback)`
  - action `/SAMPLE/archive_mfc_gas(custom, gas_readback=None, role=None)`, which outputs `_alicat_gas`
  - stream `etc` keys: `flow_sccm`, `total_flow_sccm`, `device_sccm`, `device_cylinder` and `device_gas`

- [ ] **Step 1: Write the failing test**

```python
"""archive_flow: MFC setpoints as stream samples, with Alicat gas checks (spec §5)."""

import asyncio
import logging

import pytest

from helao.core.error import ErrorCodes
from helao.core.models.sample import NoneSample, SampleStatus
from helao.deploy.hte.servers.sample.archive_driver import (
    alicat_gas_for,
    cylinder_role,
    gas_matches,
)
from helao.deploy.hte.tests.sample_fakes import FakeDB, gas, make_archive, persist

WORLD = {
    "servers": {
        "MFC": {"fast": "mfc_server", "params": {"devices": {"CO2": {"port": "COM7", "gas_position": "mfc_CO2", "gas": "CO2"}}}},
        "CALIBRATIONMFC": {"fast": "mfc_server", "params": {"devices": {"Caligas": {"port": "COM4", "gas_position": "mfc_Caligas", "gas": "O2"}}}},
        "ARMFC": {"fast": "mfc_server", "params": {"devices": {"Ar": {"port": "COM6", "gas_position": "mfc_Ar", "gas": "Ar"}}}},
    }
}
BLEND = {"O2": 10, "Ar": 90}


def _station(cal_loaded=True):
    db = FakeDB()
    co2 = persist(db, gas(50000.0, {"CO2": 1.0}))
    cal = gas(50000.0, {"O2": "10", "Ar": "90"})  # registered in percent
    cal.etc = {"alicat_gas": BLEND}
    cal = persist(db, cal)
    archive = make_archive(
        db,
        {
            "cell1_gas": ("gas", NoneSample()),
            "mfc_CO2": ("reservoir", co2),
            "mfc_Caligas": ("reservoir", cal if cal_loaded else NoneSample()),
            "mfc_Ar": ("reservoir", NoneSample()),
        },
        world_config=WORLD,
    )
    return db, archive, co2, cal


def _flow(archive, **kw):
    return asyncio.run(archive.flow(**kw))


def test_flow_records_flow_weighted_stream():
    db, archive, co2, cal = _station()
    error, s_in, s_out = _flow(archive, flows={"CO2": 18.0, "Caligas": 2.0})
    assert error == ErrorCodes.none
    (stream,) = s_out
    # CO2 18/20 = 0.9; O2 2*0.10/20 = 0.01; Ar 2*0.90/20 = 0.09 (percent -> fraction)
    assert stream.chemical == ["CO2", "O2", "Ar"]
    assert stream.partial_molarity == pytest.approx([0.9, 0.01, 0.09])
    assert stream.etc["total_flow_sccm"] == 20.0
    assert stream.etc["device_sccm"] == {"CO2": 18.0, "Caligas": 2.0}
    assert stream.etc["device_cylinder"] == {"CO2": co2.global_label, "Caligas": cal.global_label}
    assert [s.global_label for s in s_in] == [co2.global_label, cal.global_label]
    assert archive.positions.customs_dict["cell1_gas"].sample.global_label == stream.global_label
    assert db.rows[co2.global_label].volume_ml == 50000.0


def test_partial_update_merges_previous_devices_and_links_parent():
    db, archive, *_ = _station()
    _, _, (first,) = _flow(archive, flows={"CO2": 18.0, "Caligas": 2.0})
    _, s_in, (second,) = _flow(archive, flows={"Caligas": 0.0})
    assert second.etc["device_sccm"] == {"CO2": 18.0, "Caligas": 0.0}
    assert second.partial_molarity == pytest.approx([1.0])
    assert second.parent_sample_label == first.global_label
    assert SampleStatus.merged in db.rows[first.global_label].status
    assert s_in[-1].global_label == first.global_label


def test_reset_turns_gas_off():
    db, archive, *_ = _station()
    _, _, (first,) = _flow(archive, flows={"CO2": 18.0})
    error, _, s_out = _flow(archive, flows={}, reset=True)
    assert error == ErrorCodes.none and s_out == []
    assert SampleStatus.destroyed in db.rows[first.global_label].status
    assert archive.positions.customs_dict["cell1_gas"].sample.sample_type is None


def test_unbound_mfc_records_placeholder_gas(caplog):
    _, archive, *_ = _station()
    with caplog.at_level(logging.WARNING):
        _, _, (stream,) = _flow(archive, flows={"CO2": 18.0, "Ar": 2.0})
    conc = dict(zip(stream.chemical, stream.partial_molarity))
    assert conc["CO2"] == pytest.approx(0.9) and conc["Ar"] is None
    assert stream.etc["device_cylinder"]["Ar"] is None


def test_flow_without_position_is_noop():
    db = FakeDB()
    archive = make_archive(db, {}, world_config=WORLD)
    assert _flow(archive, flows={"CO2": 18.0}) == (ErrorCodes.none, [], [])


def test_readback_match_records_device_gas():
    _, archive, *_ = _station()
    _, _, (s1,) = _flow(archive, flows={"CO2": 18.0}, gas_readback="co2")
    _, _, (s2,) = _flow(archive, flows={"Caligas": 2.0}, gas_readback="HELAO_mix")
    assert s1.etc["device_gas"] == {"CO2": "co2"}
    assert s2.etc["device_gas"] == {"CO2": "co2", "Caligas": "HELAO_mix"}


def test_readback_mismatch_raises_and_records_nothing():
    db, archive, *_ = _station()
    n = len(db.created)
    with pytest.raises(ValueError, match="reads 'N2'"):
        _flow(archive, flows={"CO2": 18.0}, gas_readback="N2")
    with pytest.raises(ValueError, match="reads 'O2'"):
        _flow(archive, flows={"Caligas": 2.0}, gas_readback="O2")  # blend expected
    assert len(db.created) == n
    assert archive.positions.customs_dict["cell1_gas"].sample.sample_type is None


def test_readback_unbound_device_warns_against_config_gas(caplog):
    _, archive, *_ = _station()
    with caplog.at_level(logging.WARNING):
        _, _, (s,) = _flow(archive, flows={"Ar": 2.0}, gas_readback="N2")
    assert any("'N2'" in r.getMessage() and "Ar" in r.getMessage() for r in caplog.records)
    assert s.etc["device_gas"] == {"Ar": "N2"}


def test_gas_helpers():
    o2 = gas(1.0, {"O2": 1.0})
    blend = gas(1.0, {"O2": 0.1, "Ar": 0.9})
    blend.etc = {"alicat_gas": BLEND}
    bare_mix = gas(1.0, {"O2": 0.1, "Ar": 0.9})
    assert alicat_gas_for(o2) == "O2" and alicat_gas_for(blend) == BLEND
    with pytest.raises(ValueError, match="alicat_gas"):
        alicat_gas_for(bare_mix)
    assert gas_matches("o2", "O2") and gas_matches("Carbon Dioxide", "CO2")
    assert gas_matches("HELAO_mix", BLEND) and not gas_matches("O2", BLEND)
    assert (cylinder_role(o2), cylinder_role(blend), cylinder_role(bare_mix)) == ("o2", "calmix", "calmix")


def test_role_check_calmix_versus_o2():
    db, archive, _, cal = _station()
    cyl, alicat = asyncio.run(archive.mfc_gas("mfc_Caligas", role="calmix"))
    assert cyl.global_label == cal.global_label and alicat == BLEND
    with pytest.raises(ValueError, match="needs O2"):
        asyncio.run(archive.mfc_gas("mfc_Caligas", role="O2"))
    with pytest.raises(ValueError, match="no gas cylinder"):
        asyncio.run(archive.mfc_gas("mfc_Ar"))
    with pytest.raises(ValueError, match="reads 'N2'"):
        asyncio.run(archive.mfc_gas("mfc_CO2", gas_readback="N2"))


def test_ambient_loads_static_air():
    db, archive, *_ = _station()
    archive.positions.customs_dict["cell1_gas"].headspace_ml = 5.0
    air = persist(db, gas(1e6, {"N2": 0.78, "O2": 0.21, "Ar": 0.01}))
    _, _, (first,) = _flow(archive, flows={"CO2": 18.0})
    error, _, (atm,) = _flow(archive, ambient=air.global_label)
    assert error == ErrorCodes.none
    assert atm.source == [air.global_label] and atm.volume_ml == 5.0
    assert atm.etc["total_flow_sccm"] == 0.0
    assert atm.parent_sample_label == first.global_label
    assert archive.positions.customs_dict["cell1_gas"].sample.global_label == atm.global_label
```

Add a `get_sample` method to `FakeDB` in `tests/sample_fakes.py`. The ambient path uses it:

```python
    async def get_sample(self, label):
        row = self.rows.get(label)
        return deepcopy(row) if row is not None else None
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_flow.py -q`
Expected: FAIL with `ImportError: cannot import name 'alicat_gas_for'`.

- [ ] **Step 3: Implement the gas helpers (module level in `archive_driver.py`, above `class Archive`)**

```python
# Alicat gas-table names vs registered chemical names (lower case); extend when a
# station's MFC reports another spelling.
_GAS_ALIASES = {"carbon dioxide": "co2", "oxygen": "o2", "argon": "ar", "nitrogen": "n2"}


def _norm_gas(name) -> str:
    key = str(name).strip().lower()
    return _GAS_ALIASES.get(key, key)


def alicat_gas_for(cylinder):
    """The Alicat gas an MFC must select for ``cylinder``: ``etc.alicat_gas``, else its one chemical."""
    explicit = (cylinder.etc or {}).get("alicat_gas")
    if explicit is not None:
        return explicit
    names = list(dict.fromkeys(cylinder.chemical))
    if len(names) != 1:
        raise ValueError(
            f"cylinder {cylinder.global_label} has {len(names)} chemicals and no "
            "etc.alicat_gas; register it with register_stock(..., alicat_gas=...)"
        )
    return names[0]


def gas_matches(readback, expected) -> bool:
    """Readback vs expected gas. A blend reads back as its slot name (``HELAO_mix``, N3)."""
    if isinstance(expected, dict):
        return _norm_gas(readback).startswith("helao")
    return _norm_gas(readback) == _norm_gas(expected)


def cylinder_role(cylinder) -> str:
    """``calmix`` for a blend, else the cylinder's one chemical (normalized)."""
    explicit = (cylinder.etc or {}).get("alicat_gas")
    if isinstance(explicit, dict) or len(set(cylinder.chemical)) > 1:
        return "calmix"
    return _norm_gas(cylinder.chemical[0] if cylinder.chemical else explicit or "")
```

- [ ] **Step 4: Implement `Archive._mfc_devices`, `mfc_gas` and `flow`** (after `transfer_positions`)

```python
    def _mfc_devices(self) -> dict:
        """MFC device configs across the group: devices that declare gas_position or gas."""
        devices = {}
        for serv in (self.world_config or {}).get("servers", {}).values():
            params = (serv or {}).get("params") or {}
            for name, cfg in (params.get("devices") or {}).items():
                if isinstance(cfg, dict) and ("gas_position" in cfg or "gas" in cfg):
                    devices[name] = cfg
        return devices

    async def mfc_gas(self, custom: str, gas_readback: Optional[str] = None, role: Optional[str] = None):
        """The cylinder at ``custom`` and its Alicat gas, after optional checks.

        ``role`` (``calmix`` or ``O2``) checks what the sequence needs; ``gas_readback``
        checks the MFC's selected gas. Either failing raises ``ValueError`` (the run
        stops before any flow).
        """
        if custom not in self.positions.customs_dict:
            raise ValueError(f"no custom position '{custom}' configured")
        _, cyl = await self.custom_query_sample(custom=custom)
        if cyl.sample_type != SampleType.gas:
            raise ValueError(f"no gas cylinder loaded at '{custom}'")
        if role is not None and cylinder_role(cyl) != _norm_gas(role):
            raise ValueError(
                f"cylinder {cyl.global_label} at '{custom}' is {cylinder_role(cyl)}; this sequence needs {role}"
            )
        alicat = alicat_gas_for(cyl)
        if gas_readback is not None and not gas_matches(gas_readback, alicat):
            raise ValueError(
                f"MFC gas table reads '{gas_readback}' but cylinder {cyl.global_label} needs {alicat}"
            )
        return cyl, alicat

    async def flow(
        self,
        position: str = "cell1_gas",
        flows: Optional[dict] = None,
        reset: bool = False,
        ambient: Optional[str] = None,
        gas_readback: Optional[str] = None,
        action: Optional[Action] = None,
    ) -> tuple[ErrorCodes, list[AnySample], list[AnySample]]:
        """Record the MFC setpoints in force as a stream sample at ``position`` (spec §5).

        ``flows`` ({device: sccm}) updates the previous stream's per-device rates;
        ``reset`` starts from all-zero. ``gas_readback`` is the Alicat gas of the one
        device in ``flows``: checked against its cylinder (mismatch raises before
        anything is written) or, for an unbound device, against the config ``gas``
        (mismatch warns). ``ambient`` (an air stock label) records a static
        atmosphere instead. Without ``position`` configured this is a no-op.
        """
        if position not in self.positions.customs_dict:
            LOGGER.warning(f"archive_flow: no custom position '{position}' configured; not recorded")
            return ErrorCodes.none, [], []
        pos = self.positions.customs_dict[position]
        _, prev = await self.custom_query_sample(custom=position)
        prev = None if prev.sample_type is None else prev
        if ambient:
            air = await self.unified_db.get_sample(ambient)
            if air is None or air.sample_type != SampleType.gas:
                raise ValueError(f"ambient '{ambient}' is not a registered gas sample")
            result = sample_ops.ambient(air, prev, volume_ml=pos.headspace_ml or 0.0)
        else:
            devices = self._mfc_devices()
            rates = {} if reset or prev is None else dict(prev.etc.get("device_sccm", {}))
            rates.update({k: float(v) for k, v in (flows or {}).items()})
            gas_read = {} if reset or prev is None else dict(prev.etc.get("device_gas", {}))
            checked = next(iter(flows)) if gas_readback is not None and len(flows or {}) == 1 else None
            sources, cylinders = [], {}
            for device, sccm in rates.items():
                cfg = devices.get(device, {})
                cpos = cfg.get("gas_position", f"mfc_{device}")
                cyl = None
                if cpos in self.positions.customs_dict:
                    _, cyl = await self.custom_query_sample(custom=cpos)
                bound = cyl is not None and cyl.sample_type == SampleType.gas
                if device == checked:
                    if bound:
                        expected = alicat_gas_for(cyl)
                        if not gas_matches(gas_readback, expected):
                            raise ValueError(
                                f"MFC '{device}' gas table reads '{gas_readback}' but cylinder "
                                f"{cyl.global_label} needs {expected}; nothing recorded"
                            )
                    elif not gas_matches(gas_readback, cfg.get("gas", device)):
                        LOGGER.warning(
                            f"MFC '{device}' (no cylinder bound) reads '{gas_readback}', config gas is '{cfg.get('gas', device)}'"
                        )
                    gas_read[device] = gas_readback
                if not bound:
                    name = cfg.get("gas", device)
                    if sccm > 0:
                        LOGGER.warning(
                            f"MFC '{device}' has no cylinder loaded at '{cpos}'; recording '{name}' with unknown purity"
                        )
                    cyl = GasSample(chemical=[name], partial_molarity=[None], supplier=[""], lot_number=[""])
                frac = sample_ops.as_fraction(cyl)
                if frac is not cyl:
                    LOGGER.warning(f"cylinder {cyl.global_label} looks registered in percent; using fractions")
                cylinders[device] = cyl.global_label
                sources.append((frac, sccm))
            result = sample_ops.stream(sources, prev)
            for s in result.samples_out:
                s.etc.update(device_sccm=rates, device_cylinder=cylinders, device_gas=gas_read)
        for s in result.samples_out:
            s.sample_position = position
        samples_in, samples_out = await self.commit(
            result,
            action_uuid=action.action_uuid if action else None,
            experiment_uuid=action.experiment_uuid if action else None,
        )
        if samples_out:
            await self.custom_replace_sample(custom=position, sample=samples_out[-1])
        else:
            self.positions.customs_dict[position].unload()
            self.write_config()
        return ErrorCodes.none, samples_in, samples_out
```

- [ ] **Step 5: Add the two actions to `sample_server.py`** (after `archive_custom_add_gas`)

```python
    @app.action()
    async def archive_flow(
        ctx: ActionContext,
        position: str = "cell1_gas",
        flows: dict = Body({}, embed=True),
        reset: bool = False,
        ambient: Optional[str] = None,
        gas_readback: Optional[str] = None,
    ):
        """Record the MFC setpoints in force as a gas stream sample (sample lineage spec §5).

        Args:
            position: Custom position holding the stream.
            flows: ``{device: sccm}`` for the devices just set; others keep
                their previous rate.
            reset: Start from all devices at 0 (gas off when ``flows`` is empty).
            ambient: Label of a registered air stock; records a static atmosphere.
            gas_readback: Alicat gas of the one device in ``flows`` (from ``get_gas``
                via global params); a mismatch with its cylinder raises.

        Returns:
            The finished action dictionary; samples_in are the cylinders and the
            previous stream, samples_out the new stream.
        """
        active = await ctx.begin(action_abbr="flow")
        params = active.action.action_params
        error_code, samples_in, samples_out = await app.driver.flow(
            position=params["position"],
            flows=params["flows"],
            reset=params["reset"],
            ambient=params.get("ambient"),
            gas_readback=params.get("gas_readback"),
            action=active.action,
        )
        active.action.error_code = error_code
        await active.append_sample(samples=samples_in, IO="in")
        await active.append_sample(samples=samples_out, IO="out")
        datadict = {
            "error_code": error_code,
            "flows": params["flows"],
            "reset": params["reset"],
            "ambient": params.get("ambient"),
            "gas_readback": params.get("gas_readback"),
        }
        datamodel = DataModel(data={active.base.dflt_file_conn_key(): datadict})
        active.enqueue_data_nowait(datamodel, action=active.action)
        finished_action = await active.finish()
        return finished_action.as_dict()

    @app.action()
    async def archive_mfc_gas(
        ctx: ActionContext,
        custom: str = "",
        gas_readback: Optional[str] = None,
        role: Optional[str] = None,
    ):
        """Alicat gas for the cylinder at ``custom``, with optional checks (spec §5).

        Args:
            custom: ``mfc_<device>`` position holding the cylinder.
            gas_readback: The MFC's selected gas (from ``get_gas``); a mismatch raises.
            role: ``calmix`` or ``O2``: what the sequence needs on this MFC; a
                mismatch raises.

        Returns:
            The finished action dictionary; ``action_output['_alicat_gas']`` is the
            gas to select (a short name or a ``{gas: percent}`` blend).
        """
        active = await ctx.begin(action_abbr="mfc_gas")
        params = active.action.action_params
        cyl, alicat = await app.driver.mfc_gas(
            params["custom"], gas_readback=params.get("gas_readback"), role=params.get("role")
        )
        await active.append_sample(samples=[cyl], IO="in")
        active.set_output(_alicat_gas=alicat)
        datadict = {"custom": params["custom"], "alicat_gas": alicat, "gas_readback": params.get("gas_readback")}
        datamodel = DataModel(data={active.base.dflt_file_conn_key(): datadict})
        active.enqueue_data_nowait(datamodel, action=active.action)
        finished_action = await active.finish()
        return finished_action.as_dict()
```

Gate: append the following to `_additions.json`:

```json
  {"module": "sample_server.py", "path": "/SAMPLE/archive_flow", "method": "post", "date": "2026-12-15", "why": "records MFC setpoints as a gas stream sample, with the Alicat gas readback checked against the cylinder (sample lineage spec §5)"},
  {"module": "sample_server.py", "path": "/SAMPLE/archive_mfc_gas", "method": "post", "date": "2026-12-15", "why": "derives the Alicat gas for a bound cylinder and checks role and readback before any ECMS flow (sample lineage spec §5)"}
```

- [ ] **Step 6: Run the tests and confirm they pass**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_archive_flow.py helao/deploy/hte/tests/test_route_checklist.py -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
"$JOB/run.sh" black helao/deploy/hte/servers/sample/archive_driver.py helao/deploy/hte/servers/sample/sample_server.py helao/deploy/hte/tests/test_archive_flow.py helao/deploy/hte/tests/sample_fakes.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/sample/archive_driver.py servers/sample/sample_server.py tests/test_archive_flow.py tests/sample_fakes.py tests/checklists/_additions.json
git -C "$H" commit -m "feat(sample): archive_flow streams with Alicat gas checks; archive_mfc_gas; ambient air"
```

---

### Task 12b: MFC `get_gas` and `select_gas` actions

**Files:**
- Modify: `helao/deploy/hte/servers/mfc/alicat_driver.py` (add `AliCatMFC.get_gas` and `AliCatMFC.select_gas` after `set_gas_mixture` :313-330)
- Modify: `helao/deploy/hte/servers/mfc/mfc_server.py` (two actions after `set_gas` :307-327)
- Modify: `helao/deploy/hte/tests/checklists/_additions.json`
- Test: `helao/deploy/hte/tests/test_mfc_gas_actions.py`

**Interfaces:**
- Produces:
  - `AliCatMFC.get_gas(device_name) -> str | None`: the `gas` field of one status frame, read with polling paused.
  - `AliCatMFC.select_gas(device_name, gas: int | str | dict)`: a str or int calls `set_gas`; a dict calls `set_gas_mixture`. A blend that does not sum to 100 raises `ValueError`.
  - action `/<MFC server>/get_gas(device_name)`, which outputs `_mfc_gas`
  - action `/<MFC server>/select_gas(device_name, gas)`

These are new action routes, so they need only `_additions.json` entries. Adding a route is allowed; no frozen route changes. The private `/set_gas_mixture` route stays as it is.

- [ ] **Step 1: Write the failing test** (fake controllers; no serial port)

```python
"""AliCatMFC gas readback and selection over fake controllers (no hardware)."""

import asyncio

import pytest

from helao.deploy.hte.servers.mfc.alicat_driver import AliCatMFC


class FakeFC:
    def __init__(self, gas):
        self.gas, self.calls = gas, []

    def get_status(self):
        return {"mass_flow": 0.0, "pressure": 14.7, "control_point": "mass flow", "gas": self.gas}

    def set_gas(self, gas):
        self.calls.append(("set_gas", gas))
        self.gas = "HELAO_mix" if gas == 236 else gas
        return {"gas": self.gas}

    def delete_mix(self, n):
        self.calls.append(("delete_mix", n))

    def create_mix(self, mix_no, name, gases):
        self.calls.append(("create_mix", mix_no, name, gases))


def _driver(fc):
    drv = object.__new__(AliCatMFC)
    drv.fcs = {"Caligas": fc}
    drv.fcs_last_mode = {}
    drv.config_dict = {"devices": {"Caligas": {}}}
    drv.polling_paused = []

    async def stop_polling():
        drv.polling_paused.append("stop")

    async def start_polling():
        drv.polling_paused.append("start")

    drv.stop_polling, drv.start_polling = stop_polling, start_polling
    return drv


def test_get_gas_reads_status_frame_with_polling_paused():
    drv = _driver(FakeFC("O2"))
    assert asyncio.run(drv.get_gas("Caligas")) == "O2"
    assert drv.polling_paused == ["stop", "start"]


def test_select_gas_single_and_blend():
    fc = FakeFC("N2")
    drv = _driver(fc)
    asyncio.run(drv.select_gas("Caligas", "O2"))
    assert fc.calls[-1] == ("set_gas", "O2")
    asyncio.run(drv.select_gas("Caligas", {"O2": 10, "Ar": 90}))
    assert ("create_mix", 236, "HELAO_mix", {"O2": 10, "Ar": 90}) in fc.calls
    assert asyncio.run(drv.get_gas("Caligas")) == "HELAO_mix"


def test_select_gas_rejects_blend_not_summing_to_100():
    drv = _driver(FakeFC("N2"))
    with pytest.raises(ValueError, match="100"):
        asyncio.run(drv.select_gas("Caligas", {"O2": 10, "Ar": 80}))
```

Before writing `_driver`, read `AliCatMFC.__init__` (:60-105) and `get_device_status` (:215-249). If `get_device_status` touches other attributes, set them on the bare instance the same way; that is test scaffolding only. `polling_paused` belongs to the test, not to the driver.

- [ ] **Step 2: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_mfc_gas_actions.py -q`
Expected: FAIL with `AttributeError: 'AliCatMFC' object has no attribute 'get_gas'`.

- [ ] **Step 3: Implement in `alicat_driver.py`** (after `set_gas_mixture`)

```python
    async def get_gas(self, device_name: str) -> Optional[str]:
        """The gas currently selected on one device (status-frame ``gas`` field), or None."""
        await self.stop_polling()
        try:
            status = self.get_device_status(device_name)
        finally:
            await self.start_polling()
        return None if status is None else status.get("gas")

    async def select_gas(self, device_name: str, gas: Union[int, str, dict]):
        """Select a pure gas (name or index) or program and select a ``{gas: pct}`` blend."""
        if isinstance(gas, dict):
            resp = await self.set_gas_mixture(device_name, gas)
            if resp == {}:
                raise ValueError(f"gas blend {gas} does not sum to 100")
            return resp
        return await self.set_gas(device_name, gas)
```

- [ ] **Step 4: Add the actions in `mfc_server.py`** (after `set_gas`)

```python
        @app.action()
        async def get_gas(
            ctx: ActionContext,
            device_name: app.driver.dev_mfcs = devices[0],
        ):
            """Read the gas selected on the chosen device (Alicat status frame).

            Returns:
                The finished action dictionary; ``action_output['_mfc_gas']`` is the
                gas short name (a custom blend reads as its slot name, ``HELAO_mix``).
            """
            active = await ctx.begin(action_abbr="get_gas")
            gas = await app.driver.get_gas(active.action.action_params["device_name"])
            if gas is None:
                active.action.error_code = ErrorCodes.not_available
            active.set_output(_mfc_gas=gas)
            finished_action = await active.finish()
            return finished_action.as_dict()

        @app.action()
        async def select_gas(
            ctx: ActionContext,
            device_name: app.driver.dev_mfcs = devices[0],
            gas: Union[str, dict] = Body("N2", embed=True),
        ):
            """Select a pure gas (short name) or a ``{gas: percent}`` blend on the device.

            Fed by SAMPLE ``archive_mfc_gas`` through global params, so a cylinder's
            gas table is set from its registration.

            Returns:
                The finished action dictionary.
            """
            active = await ctx.begin(action_abbr="select_gas")
            params = active.action.action_params
            await app.driver.select_gas(params["device_name"], params["gas"])
            finished_action = await active.finish()
            return finished_action.as_dict()
```

Add `from helao.core.error import ErrorCodes` to the `mfc_server.py` imports. Then append to `_additions.json`:

```json
  {"module": "mfc_server.py", "path": "/MFC/get_gas", "method": "post", "date": "2026-12-15", "why": "ECMS records and checks the Alicat gas table before each flow (sample lineage spec §5)"},
  {"module": "mfc_server.py", "path": "/MFC/select_gas", "method": "post", "date": "2026-12-15", "why": "ECMS selects each MFC's gas table from its bound cylinder (pure gas or blend) at sequence start (sample lineage spec §5)"}
```

(The frozen `mfc_server.json` extracts paths with the `MFC` server key, as in `/MFC/acquire_flowrate`; the existing `mfc_server.py` entry in `_additions.json` follows the same form.) Also add `get_gas`/`select_gas` rows to `servers/mfc/README.md` `## Outputs` (`_mfc_gas`: str, gas short name; file:line of the action).

- [ ] **Step 5: Run and commit**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_mfc_gas_actions.py helao/deploy/hte/tests/test_route_checklist.py helao/deploy/hte/tests/test_readme_outputs.py -q
"$JOB/run.sh" black helao/deploy/hte/servers/mfc/alicat_driver.py helao/deploy/hte/servers/mfc/mfc_server.py helao/deploy/hte/tests/test_mfc_gas_actions.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/mfc/alicat_driver.py servers/mfc/mfc_server.py servers/mfc/README.md tests/test_mfc_gas_actions.py tests/checklists/_additions.json
git -C "$H" commit -m "feat(mfc): get_gas and select_gas actions"
```

Expected: PASS before the commit.

---

### Task 13: ECMS — config-bound cylinders, Alicat gas set/check, flows, renames

**Files:**
- Modify (parent): `helao/helpers/premodels.py` (`ActionPlanMaker.helao_cfg`, `ActionPlanMaker.server_params`)
- Test (parent): `helao/core/tests/test_apm_server_params.py`
- Modify (hte): `experiments/ECMS_exp.py`, `sequences/ECMS_seq.py`, `configs/ecms3.yml`; create `configs/ecms3_cal.py`
- Test (hte): `tests/test_ecms_caligas.py` (rewrite), `tests/test_seqexp_fixes.py` (`CALIBRATIONMFCSECOND` -> `ARMFC`)

**Interfaces:**
- Consumes:
  - `sample_ref` (Task 10)
  - `archive_flow`, `archive_mfc_gas` (Task 12)
  - `get_gas`, `select_gas` (Task 12b)
  - `also_custom` (Task 8)
- Produces:
  - `ActionPlanMaker.server_params(server_key) -> dict` reads `config_loader.CONFIG` at call time. The class attribute `ActionPlanMaker.helao_cfg: Optional[dict] = None` overrides it, as a test seam. If neither is set, it raises `RuntimeError`.
  - `_ECMS_MFC = {"CO2": MFC_server, "Caligas": CALIBRATIONMFC_server, "Ar": ARMFC_server}`
  - `_ecms_mfc(apm, device, flowrate_sccm, ramp_sccm_sec, then=..., start=asc.no_wait, record=True)` emits, in order: `get_gas`, `archive_flow` (`wait_for_previous`, gas readback from global params), `set_flowrate` (`wait_for_previous`), then the hold valve.
  - experiment `ECMS_sub_load_cylinders(caligas_role: Optional[str] = None)`
  - `ECMS_seq._finish(epm, calibration: bool) -> list`. Every ECMS sequence returns through it, so `ECMS_sub_load_cylinders` runs first.
  - renamed device `Ar`, server key `ARMFC`, param `Arflowrate_sccm`; non-calibration sequence param `O2flowrate_sccm`

**Where experiments run:**
- The orchestrator calls experiment functions in its own process, through `orch_dispatch.py` (`orch.experiment_lib[...]`).
- That process was started by `launcher_bootstrap.py`, which calls `config_loader.install_global_config(...)` before the app is built. `factory.py` (`from_global_config()`) raises when it is missing.
- So `config_loader.CONFIG` is installed wherever an experiment is planned, and `server_params` reads it as a module attribute at call time. Never `from ... import CONFIG`: that captures None at import.

- [ ] **Step 1: Parent accessor: write the failing test**

Create `helao/core/tests/test_apm_server_params.py`:

```python
"""ActionPlanMaker.server_params: running-config params for experiments."""

import pytest

from helao.helpers import config_loader
from helao.helpers.premodels import ActionPlanMaker

CFG = {"servers": {"CALIBRATIONMFC": {"params": {"devices": {"Caligas": {"cylinder": "h__gas__4"}}}}}}


def _plan():
    apm = ActionPlanMaker()
    return apm.server_params("CALIBRATIONMFC")


def test_reads_installed_config_at_call_time(monkeypatch):
    monkeypatch.setattr(ActionPlanMaker, "helao_cfg", None)
    monkeypatch.setattr(config_loader, "CONFIG", CFG)
    assert _plan()["devices"]["Caligas"]["cylinder"] == "h__gas__4"


def test_override_wins_and_missing_config_raises(monkeypatch):
    monkeypatch.setattr(config_loader, "CONFIG", None)
    monkeypatch.setattr(ActionPlanMaker, "helao_cfg", CFG)
    assert _plan()["devices"]["Caligas"]["cylinder"] == "h__gas__4"
    monkeypatch.setattr(ActionPlanMaker, "helao_cfg", None)
    with pytest.raises(RuntimeError, match="CONFIG is not installed"):
        _plan()


def test_unknown_server_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(ActionPlanMaker, "helao_cfg", CFG)
    with pytest.raises(KeyError, match="NOPE"):
        ActionPlanMaker().server_params("NOPE")
```

Run: `"$JOB/run.sh" python -m pytest helao/core/tests/test_apm_server_params.py -q`
Expected: FAIL with `AttributeError: ... 'helao_cfg'`.

- [ ] **Step 2: Implement in `helao/helpers/premodels.py`**

In `class ActionPlanMaker`, add a class attribute below the docstring, and add the method after `add_actions`:

```python
    #: Test seam: a config dict used instead of ``config_loader.CONFIG`` by
    #: :meth:`server_params` (mirrors ``helao_cfg`` in ``server_api.py``).
    helao_cfg: Optional[dict] = None

    def server_params(self, server_key: str) -> dict:
        """``params`` of ``server_key`` in the running config, read at call time.

        Experiments run in the orchestrator, whose launcher installed
        ``config_loader.CONFIG``; read it as a module attribute here, never via
        ``from ... import CONFIG`` (that captures None at import).
        """
        from helao.helpers import config_loader

        cfg = self.helao_cfg if self.helao_cfg is not None else config_loader.CONFIG
        if cfg is None:
            raise RuntimeError(
                "config_loader.CONFIG is not installed; server_params needs a launched "
                "group (tests set ActionPlanMaker.helao_cfg)"
            )
        try:
            server = cfg["servers"][server_key]
        except KeyError:
            raise KeyError(f"server '{server_key}' is not in the running config") from None
        return dict((server or {}).get("params") or {})
```

Add to the class docstring's Attributes: `helao_cfg: Class-level override for :meth:`server_params` (tests).` Make sure `Optional` is imported from `typing` in this module.

Run the test again (expected: PASS) and commit in the parent repo:

```bash
"$JOB/run.sh" black helao/helpers/premodels.py helao/core/tests/test_apm_server_params.py
git -C "$W" add helao/helpers/premodels.py helao/core/tests/test_apm_server_params.py
git -C "$W" commit -m "feat(premodels): ActionPlanMaker.server_params reads the running config"
```

- [ ] **Step 3: Rewrite the ECMS test file (failing)**

Replace `helao/deploy/hte/tests/test_ecms_caligas.py` with:

```python
"""ECMS gas metadata: config-bound cylinders, Alicat gas checks, flows (spec §5)."""

import pytest

from helao.core.models.action_start_condition import ActionStartCondition
from helao.deploy.hte.experiments import ECMS_exp as E
from helao.deploy.hte.sequences import ECMS_seq as S
from helao.helpers.premodels import ActionPlanMaker, Experiment

CFG = {
    "servers": {
        "MFC": {"fast": "mfc_server", "params": {"devices": {"CO2": {"gas": "CO2", "cylinder": "h__gas__1"}}}},
        "CALIBRATIONMFC": {"fast": "mfc_server", "params": {"devices": {"Caligas": {"gas": "O2", "cylinder": "h__gas__2"}}}},
        "ARMFC": {"fast": "mfc_server", "params": {"devices": {"Ar": {"gas": "Ar"}}}},
    }
}


@pytest.fixture(autouse=True)
def running_config(monkeypatch):
    monkeypatch.setattr(ActionPlanMaker, "helao_cfg", CFG)


def _actions(fn, **kw):
    exp = Experiment(experiment_name=fn.__name__, experiment_params={})
    return [a.model_dump(mode="json") for a in fn(exp, **kw)]


def _names(acts):
    return [(a["action_server"]["server_name"], a["action_name"]) for a in acts]


def test_each_setpoint_checks_gas_then_records_then_flows():
    acts = _actions(E.ECMS_sub_cali, CO2flowrate_sccm=19.0, Califlowrate_sccm=1.0)
    names = _names(acts)
    i = names.index(("MFC", "get_gas"))
    assert names[i : i + 4] == [
        ("MFC", "get_gas"),
        ("SAMPLE", "archive_flow"),
        ("MFC", "set_flowrate"),
        ("MFC", "cancel_hold_valve_action"),
    ]
    assert acts[i]["to_global_params"] == ["_mfc_gas"]
    flow = acts[i + 1]
    assert flow["action_params"] == {"flows": {"CO2": 19.0}, "reset": False}
    assert flow["from_global_act_params"] == {"_mfc_gas": "gas_readback"}
    prev = int(ActionStartCondition.wait_for_previous)
    assert flow["start_condition"] == prev and acts[i + 2]["start_condition"] == prev
    assert ("CALIBRATIONMFC", "get_gas") in names
    assert acts[-1]["action_name"] == "wait"


def test_load_cylinders_orders_check_before_flow():
    acts = _actions(E.ECMS_sub_load_cylinders, caligas_role="O2")
    got = [(n, a["action_params"]) for (_, n), a in zip(_names(acts), acts)]
    cal = [x for x in got if x[1].get("custom") == "mfc_Caligas" or x[1].get("device_name") == "Caligas"]
    assert [n for n, _ in cal] == [
        "archive_custom_unload",
        "archive_custom_load",
        "archive_mfc_gas",
        "select_gas",
        "get_gas",
        "archive_mfc_gas",
    ]
    assert cal[1][1]["load_sample_in"]["sample_no"] == 2
    assert cal[2][1] == {"custom": "mfc_Caligas", "role": "O2"}
    assert "set_flowrate" not in [n for n, _ in got]
    # Ar has no cylinder in the config: not loaded, left to archive_flow's warning path
    assert not [x for x in got if x[1].get("custom") == "mfc_Ar"]
    sel = next(a for a in acts if a["action_name"] == "select_gas")
    assert sel["from_global_act_params"] == {"_alicat_gas": "gas"}


def test_load_cylinders_without_caligas_cylinder_fails_before_any_action(monkeypatch):
    cfg = {"servers": {**CFG["servers"], "CALIBRATIONMFC": {"params": {"devices": {"Caligas": {"gas": "O2"}}}}}}
    monkeypatch.setattr(ActionPlanMaker, "helao_cfg", cfg)
    with pytest.raises(ValueError, match="no cylinder"):
        _actions(E.ECMS_sub_load_cylinders, caligas_role="calmix")


@pytest.mark.parametrize("fn", [E.ECMS_sub_alloff, E.ECMS_sub_normal_state])
def test_all_off_zeroes_three_mfcs_and_records_one_reset(fn):
    acts = _actions(fn)
    zeroed = {a["action_params"]["device_name"] for a in acts if a["action_name"] == "set_flowrate"}
    assert zeroed == {"CO2", "Caligas", "Ar"}
    flows = [a["action_params"] for a in acts if a["action_name"] == "archive_flow"]
    assert flows == [{"flows": {}, "reset": True}]


def test_unload_cell_leaves_cylinders_and_ends_stream():
    acts = _actions(E.ECMS_sub_unload_cell)
    assert [(a["action_name"], a["action_params"]) for a in acts] == [
        ("archive_custom_unload", {"custom": "cell1_we"}),
        ("archive_flow", {"flows": {}, "reset": True}),
    ]


def test_pstat_actions_take_the_stream():
    acts = _actions(E.ECMS_sub_CA)
    q = [a for a in acts if a["action_name"] == "archive_custom_query_sample"]
    assert q and all(
        a["action_params"] == {"custom": "cell1_we", "also_custom": "cell1_gas"} for a in q
    )


def test_removed_and_renamed_names():
    assert not hasattr(E, "ECMS_sub_load_gas") and "ECMS_sub_load_gas" not in E.EXPERIMENTS
    assert "ECMS_sub_load_cylinders" in E.EXPERIMENTS
    assert set(E._ECMS_MFC) == {"CO2", "Caligas", "Ar"}
    assert E._ECMS_MFC["Ar"].server_name == "ARMFC"


def test_old_param_names_map(caplog):
    acts = _actions(E.ECMS_sub_threegascali, Califlowrate_two_sccm=3.0)
    ar = [a for a in acts if a["action_name"] == "set_flowrate" and a["action_params"]["device_name"] == "Ar"]
    assert ar[0]["action_params"]["flowrate_sccm"] == 3.0
    acts = _actions(E.ECMS_sub_cali, Califlowrate_sccm=1.0, caligas_sample_no=7)
    assert "archive_custom_load" not in [a["action_name"] for a in acts]
    assert any("caligas_sample_no" in r.getMessage() for r in caplog.records)
    for kw in ({"Califlowrate_sccm": [2.0]}, {"O2flowrate_sccm": [2.0]}):
        exps = S.ECMS_CV_recirculation_mixedreactant(CO2flowrate_sccm=[1.0], **kw)
        cali = [e for e in exps if e.experiment_name == "ECMS_sub_cali"]
        assert [e.experiment_params["Califlowrate_sccm"] for e in cali] == [2.0]


def _role(exps):
    assert exps[0].experiment_name == "ECMS_sub_load_cylinders"
    return exps[0].experiment_params["caligas_role"]


def test_calibration_sequences_need_a_calibration_mix():
    for seq in ("ECMS_MS_calibration", "ECMS_MS_calibration_recirculation", "ECMS_MS_pulsecalibration"):
        assert _role(getattr(S, seq)()) == "calmix", seq


def test_non_calibration_sequences_need_o2_only_when_caligas_flows():
    assert _role(S.ECMS_CV_recirculation_mixedreactant(CO2flowrate_sccm=[1.0], O2flowrate_sccm=[2.0])) == "O2"
    assert _role(S.ECMS_CV_recirculation_mixedreactant(CO2flowrate_sccm=[1.0], O2flowrate_sccm=[0.0])) is None


def test_every_sequence_starts_with_the_cylinder_load():
    retired = {"ECMS_MS_calibration_second"}
    for name in S.SEQUENCES:
        fn = getattr(S, name)
        if name in retired:
            with pytest.raises(ValueError, match="ecms3_cal"):
                fn()
            continue
        assert fn()[0].experiment_name == "ECMS_sub_load_cylinders", name


def test_second_mfc_calibration_is_retired():
    with pytest.raises(ValueError, match="ecms3_cal"):
        _actions(E.ECMS_sub_cali_second, Califlowrate_sccm=1.0)


def test_ecms3_cal_patches_only_caligas():
    from helao.helpers.config_loader import read_config

    base, cal = read_config("ecms3"), read_config("ecms3_cal")
    dev = lambda c: c["servers"]["CALIBRATIONMFC"]["params"]["devices"]["Caligas"]
    assert dev(base)["gas"] == "O2" and dev(cal)["gas"] == "CalMix"
    assert {k: v["port"] for k, v in cal["servers"].items()} == {k: v["port"] for k, v in base["servers"].items()}
    assert cal["root"] == base["root"]
    assert "ARMFC" in base["servers"] and "CALIBRATIONMFCSECOND" not in base["servers"]
```

In `tests/test_seqexp_fixes.py`, replace `test_ecms_cali_second_drives_second_mfc` (it covered the retired behaviour) with:

```python
def test_ecms_ar_device_lives_on_armfc():
    assert ECMS_exp._ECMS_MFC["Ar"].server_name == "ARMFC"
```

- [ ] **Step 4: Run it and confirm it fails**

Run: `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_ecms_caligas.py helao/deploy/hte/tests/test_seqexp_fixes.py -q`
Expected: FAIL. `ECMS_sub_load_cylinders` is missing and `_ECMS_MFC` still has `Caligassecond`.

- [ ] **Step 5: Configs.** This step needs the cylinder labels from the user (N7). The rest of the step does not wait on them.

`configs/ecms3.yml`:
- In SAMPLE `positions.custom`, use the block below. `caligas` is removed; `cell1_gas` is a gas position, with `headspace_ml` added only once the user gives the value (N4).

```yaml
        # changing this list resets the SAMPLE server's saved custom positions once at restart; unload cell1_we first
        custom:
          cell1_we: cell
          cell1_gas:
            type: gas
          mfc_CO2: reservoir
          mfc_Caligas: reservoir
          mfc_Ar: reservoir
```

- Rename the server key `CALIBRATIONMFCSECOND` to `ARMFC` and its device `Caligassecond` to `Ar`.
- Give each MFC device `gas_position` and `gas`, plus `cylinder` once the label is known:

```yaml
        CO2:
          port: COM7
          unit_id: A
          gas_position: mfc_CO2
          gas: CO2
        # (under CALIBRATIONMFC)
        Caligas:
          port: COM4 # needs to update
          unit_id: A
          gas_position: mfc_Caligas
          gas: O2
          cylinder: <O2 cylinder global_label from the user, N7>
        # (under ARMFC)
        Ar:
          port: COM6 # needs to update
          unit_id: A
          gas_position: mfc_Ar
          gas: Ar
```

The `cylinder:` line under `Caligas` is written only with the real label; do not commit a literal `<...>`. Without it, every sequence that flows Caligas fails at its first experiment, which is the intended guard. Add `cylinder:` to `CO2`/`Ar` only if the user gives those labels too.

Create `configs/ecms3_cal.py`. `read_config` accepts `.py` configs that define `config`, and the `ecms3` prefix glob (`ecms3.*`) does not match `ecms3_cal.py`:

```python
"""ecms3 with the calibration mix on the shared Caligas MFC.

The operator moves the Caligas inlet tubing between the O2 cylinder (ecms3) and
the calibration-mix cylinder (this config) until dedicated hardware arrives.
Everything else, ports and root included, is ecms3.yml, so the two groups must
never run together.
"""

from pathlib import Path

from helao.helpers.yml_tools import yml_load

#: global_label of the calibration-mix cylinder (registered with alicat_gas=...)
CALMIX_CYLINDER = None  # N7: set from the user before Task 18

config = yml_load(Path(__file__).with_name("ecms3.yml"))
_caligas = config["servers"]["CALIBRATIONMFC"]["params"]["devices"]["Caligas"]
_caligas["gas"] = "CalMix"
if CALMIX_CYLINDER:
    _caligas["cylinder"] = CALMIX_CYLINDER
else:
    _caligas.pop("cylinder", None)  # never inherit the O2 binding
```

`CALMIX_CYLINDER = None` is the deliberate guard while N7 is open: calibration sequences fail at their first experiment until the label is set. It is not a placeholder for code.

- [ ] **Step 6: Implement in `ECMS_exp.py`**

1. Imports: `from typing import Optional` (if missing); `from helao.helpers.helao_logging import make_logger`; `LOGGER = make_logger(__file__)`; `from helao.deploy.hte.experiments.samples_exp import sample_ref` (beside `add_to_cell`).
2. Rename `CALIBRATIONMFCSECOND_server` to `ARMFC_server = MachineModel(server_name="ARMFC", machine_name=ORCH_HOST)` and update the module docstring's server list. Set `_ECMS_MFC = {"CO2": MFC_server, "Caligas": CALIBRATIONMFC_server, "Ar": ARMFC_server}`. Replace every remaining device string `"Caligassecond"` with `"Ar"`; `rg -n Caligassecond` must return nothing in this file afterwards. `EXPERIMENTS`: remove `"ECMS_sub_load_gas"`, add `"ECMS_sub_load_cylinders"`.
3. Replace `_ecms_mfc` with:

```python
def _ecms_mfc(
    apm,
    device,
    flowrate_sccm,
    ramp_sccm_sec,
    then="cancel_hold_valve_action",
    start=asc.no_wait,
    record=True,
):
    """Set one MFC's flow rate and release (or close) its hold valve.

    With ``record``: read the MFC's gas table, record the stream with that
    readback (archive_flow raises on a cylinder mismatch), and only then change
    the setpoint, each step waiting for the previous one (N5).
    """
    mfc = _ECMS_MFC[device]
    if record:
        apm.add(mfc, "get_gas", {"device_name": device}, start, to_global_params=["_mfc_gas"])
        apm.add(
            SAMPLE_server,
            "archive_flow",
            {"flows": {device: flowrate_sccm}, "reset": False},
            asc.wait_for_previous,
            from_global_act_params={"_mfc_gas": "gas_readback"},
        )
        start = asc.wait_for_previous
    apm.add(
        mfc,
        "set_flowrate",
        {"flowrate_sccm": flowrate_sccm, "ramp_sccm_sec": ramp_sccm_sec, "device_name": device},
        start,
    )
    apm.add(mfc, then, {"device_name": device}, asc.no_wait)
```

4. `ECMS_sub_normal_state` and `ECMS_sub_alloff`: make both loops `for device in ("CO2", "Caligas", "Ar"):` (D9: alloff gains `Ar`), pass `record=False`, and after the loop add `apm.add(SAMPLE_server, "archive_flow", {"flows": {}, "reset": True})`. Docstring line: `Records the gas stream as off (archive_flow reset).`
5. `ECMS_sub_unload_cell`: replace its body after `apm = ActionPlanMaker()` with:

```python
    apm.add(SAMPLE_server, "archive_custom_unload", {"custom": "cell1_we"})
    apm.add(SAMPLE_server, "archive_flow", {"flows": {}, "reset": True})
    return apm.planned_actions
```

   Docstring: `Unload the cell (cell1_we) and end the gas stream (cell1_gas emptied, atmosphere unknown). MFC cylinder bindings stay.`
6. `_ecms_pstat` and the query in `ECMS_sub_pulseCA`: change `{"custom": "cell1_we"}` to `{"custom": "cell1_we", "also_custom": "cell1_gas"}`.
7. Delete `ECMS_sub_load_gas` and `_load_caligas`.
8. `ECMS_sub_cali`: keep the `caligas_sample_no: int = 0` parameter and replace its `_load_caligas(...)` call with:

```python
    if caligas_sample_no:
        LOGGER.warning(
            "caligas_sample_no is ignored: the Caligas cylinder comes from the running config (MFC device `cylinder:`)"
        )
```

   Docstring: `caligas_sample_no: Deprecated, ignored (config is the source of truth).`
9. `ECMS_sub_cali_second` is BLOCKED on N2. The recommendation: keep its signature and replace its body with:

```python
    raise ValueError(
        "ECMS_sub_cali_second is retired: the second MFC now carries Ar. "
        "Run ECMS_MS_calibration under the ecms3_cal config instead."
    )
```

10. `ECMS_sub_threegascali` and `ECMS_sub_inertgascali` take the D13-style rename:
   - rename the parameter `Califlowrate_two_sccm` to `Arflowrate_sccm`, keeping its default;
   - add the parameter `Califlowrate_two_sccm: Optional[float] = None` last;
   - start the body with:

```python
    if Califlowrate_two_sccm is not None:  # old name, kept for restored queues (D13)
        Arflowrate_sccm = Califlowrate_two_sccm
```

   - then use `Arflowrate_sccm` in the `_ecms_mfc(apm, "Ar", ...)` call;
   - docstrings: `Arflowrate_sccm: Ar MFC flow rate (sccm).` and `Califlowrate_two_sccm: Deprecated name of Arflowrate_sccm.`
11. Add:

```python
@experiment(version=1)
def ECMS_sub_load_cylinders(caligas_role: Optional[str] = None) -> list:
    """Load each MFC's configured cylinder, select its Alicat gas, read back and check.

    Cylinders come from the running config (MFC device ``cylinder:``). A device
    without one is left unbound (archive_flow records its config ``gas`` with a
    warning). ``caligas_role`` is what this sequence needs on the shared Caligas
    MFC: ``calmix`` (calibration) or ``O2``; the SAMPLE check raises on a
    mismatch, before any flow.

    Returns:
        List of planned actions for the orchestrator.
    """
    apm = ActionPlanMaker()
    for device, mfc in _ECMS_MFC.items():
        cfg = (apm.server_params(mfc.server_name).get("devices") or {}).get(device) or {}
        label = cfg.get("cylinder")
        if not label:
            if device == "Caligas" and caligas_role is not None:
                raise ValueError(
                    f"this sequence flows Caligas ({caligas_role}) but the running config "
                    "binds no cylinder to it; set `cylinder:` on the Caligas MFC device"
                )
            continue
        pos = cfg.get("gas_position", f"mfc_{device}")
        apm.add(SAMPLE_server, "archive_custom_unload", {"custom": pos})
        apm.add(SAMPLE_server, "archive_custom_load", {"custom": pos, "load_sample_in": sample_ref("gas", label)})
        apm.add(
            SAMPLE_server,
            "archive_mfc_gas",
            {"custom": pos, "role": caligas_role if device == "Caligas" else None},
            to_global_params=["_alicat_gas"],
        )
        apm.add(
            mfc,
            "select_gas",
            {"device_name": device},
            asc.wait_for_previous,
            from_global_act_params={"_alicat_gas": "gas"},
        )
        apm.add(mfc, "get_gas", {"device_name": device}, asc.wait_for_previous, to_global_params=["_mfc_gas"])
        apm.add(
            SAMPLE_server,
            "archive_mfc_gas",
            {"custom": pos},
            asc.wait_for_previous,
            from_global_act_params={"_mfc_gas": "gas_readback"},
        )
    return apm.planned_actions
```

The test expects the role-check params to be exactly `{"custom": "mfc_Caligas", "role": "O2"}`, and for other devices `{"custom": pos, "role": None}`. If the planner strips `None` values, adjust the test's expected dict to what `apm.add` actually stores. Do not change the code to suit the test.

- [ ] **Step 7: Implement in `ECMS_seq.py`**

1. Imports: `from helao.helpers.helao_logging import make_logger`; `LOGGER = make_logger(__file__)`.
2. Add near the top:

```python
# experiment -> its Caligas setpoint param (a Caligas flow > 0 needs a bound cylinder)
_CALIGAS_FLOW = {
    "ECMS_sub_cali": "Califlowrate_sccm",
    "ECMS_sub_threegascali": "Califlowrate_sccm",
    "ECMS_sub_pulsecali": "Califlowrate_sccm",
}


def _finish(epm, calibration: bool = False) -> list:
    """Put ECMS_sub_load_cylinders first: load config cylinders, set and check Alicat gas.

    Calibration sequences need a calibration mix on Caligas; others need O2 only
    when they flow Caligas.
    """
    flows_caligas = any(
        (e.experiment_params or {}).get(_CALIGAS_FLOW.get(e.experiment_name, ""), 0) or 0
        for e in epm.planned_experiments
    )
    role = "calmix" if calibration else ("O2" if flows_caligas else None)
    epm.add("ECMS_sub_load_cylinders", {"caligas_role": role})
    epm.planned_experiments.insert(0, epm.planned_experiments.pop())
    return epm.planned_experiments
```

3. Replace every `return epm.planned_experiments` in this file with `return _finish(epm, calibration=...)`. Use `calibration=True` in `_ecms_seq_MS_calibration` and `ECMS_MS_pulsecalibration`, and `False` everywhere else. Where a sequence returns a helper's result, the helper already finished it; do not wrap it twice. Afterwards `rg -n 'return epm.planned_experiments' helao/deploy/hte/sequences/ECMS_seq.py` must list only the line inside `_finish`.
4. Calibration sequences (`ECMS_MS_calibration`, `ECMS_MS_calibration_recirculation`, `ECMS_MS_pulsecalibration`): keep `Califlowrate_sccm`. Keep the `caligas_sample_no` param, stop forwarding it to experiments, and at the top of the body add:

```python
    if caligas_sample_no:
        LOGGER.warning("caligas_sample_no is ignored: the Caligas cylinder comes from the running config")
```

   In `_ecms_seq_MS_calibration`, delete the two `"caligas_sample_no": p["caligas_sample_no"]` entries. Docstring: `caligas_sample_no: Deprecated, ignored.`
5. `ECMS_MS_calibration_second` is BLOCKED on N2. The recommendation: replace its body with the same `ValueError` text as `ECMS_sub_cali_second`, and keep it in `SEQUENCES` so restored queues fail loudly.
6. Non-calibration sequences that flow Caligas get the D13-style rename. In every sequence with a `Califlowrate_sccm` parameter except the three calibration sequences:
   - rename that parameter to `O2flowrate_sccm`, keeping its default;
   - add `Califlowrate_sccm: Optional[<same type>] = None` last;
   - start the body with `if Califlowrate_sccm is not None: O2flowrate_sccm = Califlowrate_sccm  # old name (D13)`;
   - where the body or a `_ecms_seq_*` helper reads `p["Califlowrate_sccm"]` or the local, read `O2flowrate_sccm`. The experiment param it feeds stays `"Califlowrate_sccm"`, because it is the Caligas MFC setpoint.
   - `rg -n 'Califlowrate_sccm' helao/deploy/hte/sequences/ECMS_seq.py` afterwards lists only: the three calibration sequences; the `"Califlowrate_sccm":` keys of experiment params; the deprecated-parameter lines; `_CALIGAS_FLOW`.
7. `Califlowrate_two_sccm` sequence params (`ECMS_series_CA_recirculation_mixedthreereactant`) get the same rename to `Arflowrate_sccm`. The old name is kept and mapped. Experiment params they feed become `"Arflowrate_sccm"`. Also change `"Califlowrate_two_sccm": ...` keys in `_ecms_seq_series_CA` and `ECMS_series_CA_change_gasflow` to `"Arflowrate_sccm"`. The sequence params `Califlowrate_sccm_O2`, `califlowrate_sccm_Ar` and `PreExp_Califlowrate2_sccm` are renamed to `O2flowrate_sccm`, `Arflowrate_sccm` and `PreExp_Arflowrate_sccm`; the old names stay accepted and mapped (N6). Stop and escalate on a name collision within one signature.
8. Update the comment `# used for when calibration gas is connected to second MFC_Caligassecond"` to `# retired: the second MFC now carries Ar (use ecms3_cal)`.

- [ ] **Step 8: Run the tests and confirm they pass**

```bash
"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_ecms_caligas.py helao/deploy/hte/tests/test_seqexp_fixes.py -q
"$JOB/run.sh" python run_tests.py --filter ECMS
cd "$W" && rg -n 'Caligassecond|CALIBRATIONMFCSECOND|Califlowrate_two_sccm' helao/deploy/hte -g '*.py' -g '*.yml'
```

Expected:
- PASS, and no new FAIL compared with `baseline.fail`.
- The final `rg` lists only the deprecated-parameter lines (`Califlowrate_two_sccm: Optional[...] = None` and its mapping).
- `test_ecms3_cal_patches_only_caligas` passes whether or not the N7 labels are in.

- [ ] **Step 9: Commit**

```bash
"$JOB/run.sh" black helao/deploy/hte/experiments/ECMS_exp.py helao/deploy/hte/sequences/ECMS_seq.py helao/deploy/hte/configs/ecms3_cal.py helao/deploy/hte/tests/test_ecms_caligas.py helao/deploy/hte/tests/test_seqexp_fixes.py
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add experiments/ECMS_exp.py sequences/ECMS_seq.py configs/ecms3.yml configs/ecms3_cal.py tests/test_ecms_caligas.py tests/test_seqexp_fixes.py
git -C "$H" commit -m "feat(ecms): config-bound cylinders with Alicat gas set/check; flows recorded; Ar MFC rename"
```

---

### Task 14: Cleanup, output catalogs, Phase 2 sweep

**Files:**
- Delete (parent): `helao/hexagon/domain/sample_volume.py`
- Modify (parent): `helao/helpers/sample_api.py` (`update_vol` :1143-1162, its import :29, `__all__`); `helao/helpers/sample_positions.py` (`Custom.dilution_allowed`)
- Modify (hte): `servers/sample/README.md` (`## Outputs`), `servers/pal/README.md` (`## Outputs`)

**Interfaces:**
- Consumes: everything above. After this task nothing references `update_vol`, `dilution_allowed`, `dilute` (as a sample flag) or `dilute_type`.

- [ ] **Step 1: Prove nothing calls the removed code**

```bash
cd "$W" && rg -uu -n "update_vol|sample_volume|dilution_allowed|dilute_type|\.dilute\b" --glob '*.py' helao harness run_tests.py
```

Expected hits:
- the definitions being removed (`sample_volume.py`, `sample_api.update_vol`, `sample_positions.dilution_allowed`);
- private-deployment files, which Phase 3 handles; note their paths in the task report, never in a tracked file;
- docstrings in `helao/hexagon/tests/test_boundaries.py` that use `sample_volume` as an example, which are text-only; reword them to name `sample_ops` if they read as current fact.

If any other hte or parent hit appears, stop and report it.

- [ ] **Step 2: Remove the code**

- Delete `helao/hexagon/domain/sample_volume.py`.
- In `sample_api.py`: remove `from helao.hexagon.domain.sample_volume import update_vol as domain_update_vol`, the `update_vol` function and `"update_vol"` from `__all__`. Update the module docstring: "and helpers for unpacking assemblies and retrieving lineage".
- In `sample_positions.py`, delete `Custom.dilution_allowed`, and in the `custom_type` attribute docstring change "assembly/dilution/destination behavior" to "assembly/destination behavior".

- [ ] **Step 3: Update the output catalogs (use the `helao-output-catalog` skill)**

In `helao/deploy/hte/servers/sample/README.md` `## Outputs`:
- (a) sample table fields: add the rows below. Change the `partial_molarity` row's type to `list[float | str | None]`, with the meaning "final concentration: mol/L (liquid), mole fraction (gas); None = present, unknown". Change the `dilution_factor` row to "total volume / parent volume for mixtures, else 1.0".

| field | type | structure | unit | meaning | where |
|---|---|---|---|---|---|
| `parent_sample_label` | str \| None | scalar | none | direct predecessor; None for stocks | `helao/helpers/sample_api.py` (liquid/gas/assembly DDL) |
| `etc` | dict (JSON) | object | none | streams: `flow_sccm`, `total_flow_sccm`, `device_sccm`, `device_cylinder` | same |

- (b) a new `archive_flow` section:
  - data row: `error_code, flows, reset, ambient, gas_readback`;
  - samples_in: the cylinders and the previous stream (or the air stock); samples_out: the stream or atmosphere;
  - stream `etc` keys: `flow_sccm`, `total_flow_sccm`, `device_sccm`, `device_cylinder`, `device_gas`, and `ambient`;
  - give `file:line` for `flow()` and the route.
- (b2) a new `archive_mfc_gas` section: the data row `custom, alicat_gas, gas_readback`, and the action output `_alicat_gas` (str or `{gas: percent}`). Document the cylinder registration field `etc.alicat_gas` in the sample table.
- (c) `db_get_sample` and `db_lineage` sections: their data rows and the action outputs `_fast_samples_in`, `lineage`, `lineage_partial`.
- (d) `archive_custom_query_sample`: `_fast_samples_in` now also holds `also_custom`'s sample.

Also document the `gas` custom position type and the `headspace_ml` position key in the README's config or params section.

In `servers/pal/README.md`:
- replace the `update_samples` row and the sentence "receive `dilute=false`" with one `transfer` row: endpoint `/transfer`, params `source, dest, volume_ml, kind, action_uuid, timecode`; result `(error, samples_in, samples_out)`;
- note that `PAL_dilute`/`PAL_autodilute` remain inert.

Then run `"$JOB/run.sh" python -m pytest helao/deploy/hte/tests/test_readme_outputs.py -q`. Expected: PASS.

- [ ] **Step 4: Commit both repos**

```bash
"$JOB/run.sh" black helao/helpers/sample_api.py helao/helpers/sample_positions.py
git -C "$W" add -u helao/hexagon/domain/sample_volume.py
git -C "$W" add helao/helpers/sample_api.py helao/helpers/sample_positions.py
git -C "$W" commit -m "refactor: remove update_vol and dilution_allowed (superseded by sample_ops)"
git -C "$H" rev-parse --abbrev-ref HEAD; git -C "$H" status --short
git -C "$H" add servers/sample/README.md servers/pal/README.md
git -C "$H" commit -m "docs(sample,pal): output catalog for lineage, streams, PAL transfer"
```

(`git add -u <path>` stages the deletion of that one file only.)

- [ ] **Step 5: Phase 2 sweep**

Run the sweep and its watcher exactly as in Task 0 Steps 3–4, using `$JOB/p2.log`/`$JOB/p2.done`. Then:

```bash
grep -E '^  (FAIL|TIMEOUT) ' "$JOB/p2.log" | awk '{print $2}' | sort > "$JOB/p2.fail"; comm -13 "$JOB/baseline.fail" "$JOB/p2.fail"
```

Expected: no output, or only private-deployment test files (Phase 3). Any parent or hte file listed is a bug in this phase; fix it before continuing. Also run `"$JOB/run.sh" pyright helao/hexagon/domain/sample_ops.py helao/helpers/sample_api.py helao/core/models/sample.py`. Expected: 0 errors.

---

## Phase 3 — Private deployments

Rules for this phase:
- Each private deployment is a separate nested repo at `$W/helao/deploy/<d>`, created detached in Task 0.
- Before its first change, run `git -C "$W/helao/deploy/<d>" switch -c sample-lineage`. That is allowed in **your** worktree; never in the shared clone.
- Commit there with explicit paths. Never write a private directory name into a parent-repo file.
- Report findings by path in the task report only.
- Exclude design-scratch trees from discovery: `--glob '!**/.superpowers/**' --glob '!**/notes/**'`.

### Task 15: Private experiment and sequence call sites

**Files:** discovered:

```bash
cd "$W" && rg -uu -n '"(combine|dilute)_(liquids|gases)"|source_(liquid|gas)_in|create_(liquid|gas|assembly)_sample|ECMS_sub_load_gas|archive_custom_unloadall|Caligassecond|CALIBRATIONMFCSECOND|Califlowrate_two_sccm|Califlowrate_sccm|caligas_sample_no|ECMS_sub_cali_second|ECMS_MS_calibration_second' helao/deploy --glob '!helao/deploy/{base,test,hte}/**' --glob '!**/tests/**' --glob '!**/.superpowers/**' --glob '!**/notes/**'
```

**Interfaces:** consumes `add_to_cell`, `sample_ref` and `register_stock` from `helao.deploy.hte.experiments.samples_exp`.

Recipes:
- Apply the Task 11 recipes (shapes A–F, D13 signatures) at every hit.
- `caligas_sample_no` passed through to the hte ECMS experiments or sequences is now ignored with a warning; the running config's `cylinder:` binds the cylinder. Remove the pass-through. If a private caller needs the value for anything other than forwarding it, stop and escalate.
- Renames (D8/D11): device `Caligassecond` becomes `Ar`; server key `CALIBRATIONMFCSECOND` becomes `ARMFC`; `Califlowrate_two_sccm` becomes `Arflowrate_sccm`. Calls into hte non-calibration sequences pass `O2flowrate_sccm` instead of `Califlowrate_sccm`. Old names still work, but private callers move to the new ones.
- Calls to `ECMS_sub_cali_second`/`ECMS_MS_calibration_second` are retired under N2. Stop and escalate each one, naming the path in the task report only.
- A call to `ECMS_sub_load_gas` becomes `ECMS_sub_load_cylinders` with `{"cylinders": {<device>: <sample_no>}}`.
- `archive_custom_unloadall` in an experiment that runs on a station whose config has `cell1_gas`/`mfc_*` positions (after Task 16) becomes `archive_custom_unload` of the cell position, as in D10. Other unloadall calls stay.

- [ ] **Step 1: For each deployment with hits, add a failing test in its `tests/`.** Use the Task 11 key scan, with `root` = that deployment's directory:

```python
import pathlib, re

def test_no_experiment_or_sequence_sends_dilute_or_combine_keys():
    root = pathlib.Path(__file__).resolve().parents[1]
    pat = re.compile(r"[\"'](combine|dilute)_(liquids|gases)[\"']\s*:")
    hits = [
        f"{p.relative_to(root)}:{i}"
        for d in ("experiments", "sequences")
        for p in sorted((root / d).rglob("*.py"))
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if pat.search(line)
    ]
    assert hits == []
```

If that deployment keeps tests elsewhere (check its existing `tests/` layout), adjust `parents[...]` so `root` is the deployment dir.

- [ ] **Step 2: Run it and confirm it fails:** `"$JOB/run.sh" python -m pytest helao/deploy/<d>/tests/<new file> -q`. Expected: FAIL listing the hits.
- [ ] **Step 3: Apply the recipes.**
- [ ] **Step 4: Run the new test plus that deployment's sweep.** Run `"$JOB/run.sh" python -m pytest helao/deploy/<d>/tests/<new file> -q` and `"$JOB/run.sh" python run_tests.py --filter helao/deploy/<d>`. Expected: PASS, and no file outside `baseline.fail` failing.
- [ ] **Step 5: Commit per deployment**

```bash
D="$W/helao/deploy/<d>"
"$JOB/run.sh" black <changed files, relative to $W>
git -C "$D" rev-parse --abbrev-ref HEAD; git -C "$D" status --short
git -C "$D" add <changed files, relative to $D>
git -C "$D" commit -m "refactor(experiments): additions via add_to_cell; drop dilute/combine keys"
```

---

### Task 16: Private ECMS-pattern stations: config, flows, FE/calibration analysis

**Files:** discovered:

```bash
cd "$W"
# configs that load the hte ECMS libraries
rg -uu -l 'ECMS_exp|ECMS_seq' helao/deploy/*/configs --glob '!helao/deploy/{base,test,hte}/**'
# deployment-local MFC setpoint helpers
rg -uu -n '"set_flowrate"' helao/deploy --glob '!helao/deploy/{base,test,hte}/**' --glob '*/experiments/*.py'
# analysis reading flows or the calibration cylinder
rg -uu -l 'set_flowrate|caligas|flowrate_sccm' helao/deploy --glob '!helao/deploy/{base,test,hte}/**' --glob '!**/tests/**' --glob '!**/.superpowers/**' --glob '!**/notes/**' --glob '!*/experiments/*' --glob '!*/configs/*'
```

**Interfaces:**
- Consumes: `archive_flow`, `cell1_gas`, the stream fields `etc.device_sccm`, `etc.device_cylinder`, `etc.total_flow_sccm`, and `partial_molarity` in mole fractions.
- Produces (per analysis package): `stream_from_samples_in(samples_in: list[dict]) -> dict | None`, `mfc_name(name: str) -> str`.

Recipes:
1. **Configs** found by the first search: apply the Task 13 Step 5 changes:
   - SAMPLE positions: `cell1_gas` as `{type: gas}` and one `mfc_<device>` reservoir per device;
   - MFC `gas_position`/`gas` keys, and `cylinder:` labels supplied by the user (N7);
   - the `CALIBRATIONMFCSECOND`/`Caligassecond` to `ARMFC`/`Ar` rename.
   Use that station's device names, and confirm gas names and labels with the user.
2. **Local MFC helpers** found by the second search: call the hte `_ecms_mfc(apm, device, sccm, ramp, record=True)` where the device is in `_ECMS_MFC`. Otherwise copy its order exactly: `get_gas` (`to_global_params=["_mfc_gas"]`), `archive_flow` (`wait_for_previous`, `from_global_act_params={"_mfc_gas": "gas_readback"}`), `set_flowrate` (`wait_for_previous`), hold valve. All-off helpers zero every MFC, then record `{"flows": {}, "reset": True}` once. Sequences built from local experiments start with `ECMS_sub_load_cylinders` (with `caligas_role` as in `ECMS_seq._finish`).
3. **Analysis** found by the third search: add this helper to the analysis package that reads flows (one copy per package), and test it:

```python
def stream_from_samples_in(samples_in: list[dict]) -> dict | None:
    """The gas stream an action ran under (sample lineage spec rule 8), or None for archived runs.

    Mole fractions in ``composition``; callers that work in percent multiply by 100.
    """
    for s in samples_in or []:
        etc = s.get("etc") or {}
        if s.get("sample_type") == "gas" and "total_flow_sccm" in etc:
            return {
                "device_sccm": dict(etc.get("device_sccm", {})),
                "device_cylinder": dict(etc.get("device_cylinder", {})),
                "device_gas": dict(etc.get("device_gas", {})),
                "total_flow_sccm": float(etc["total_flow_sccm"]),
                "composition": dict(zip(s.get("chemical", []), s.get("partial_molarity", []))),
            }
    return None


# archived records name the Ar MFC by its pre-2026-12-15 device and server key
_LEGACY_MFC = {"Caligassecond": "Ar", "CALIBRATIONMFCSECOND": "ARMFC"}


def mfc_name(name: str) -> str:
    """Current MFC device or server name for a name read from any record."""
    return _LEGACY_MFC.get(name, name)
```

   Route every device name and server name read from archived `set_flowrate` actions through `mfc_name` before comparing it.

   Then, where the analysis takes the latest `set_flowrate` per device before a CA, call `stream_from_samples_in(<CA action>["samples_in"])` first and use its `device_sccm`, falling back to the existing `set_flowrate` path when it returns None. Where it finds the calibration cylinder from `archive_custom_load` in the `caligas` position, look up the label `device_cylinder[<cal device>]` among the gas samples in the `samples_in` of the `archive_flow` actions first, and fall back to the existing lookup. Composition parsing that expects percent takes `100 * fraction` for streams.

- [ ] **Step 1: Write a failing test for the helper, per analysis package** (in its `tests/`):

```python
def test_stream_from_samples_in_reads_rule8_fields_and_none_for_archived_runs():
    stream = {
        "sample_type": "gas",
        "chemical": ["CO2", "O2", "Ar"],
        "partial_molarity": [0.9, 0.01, 0.09],
        "etc": {
            "flow_sccm": {"h__gas__1": 18.0, "h__gas__2": 2.0},
            "total_flow_sccm": 20.0,
            "device_sccm": {"CO2": 18.0, "Caligas": 2.0},
            "device_cylinder": {"CO2": "h__gas__1", "Caligas": "h__gas__2"},
            "device_gas": {"CO2": "CO2", "Caligas": "HELAO_mix"},
        },
    }
    cell = {"sample_type": "assembly", "etc": {}}
    got = stream_from_samples_in([cell, stream])
    assert got == {
        "device_sccm": {"CO2": 18.0, "Caligas": 2.0},
        "device_cylinder": {"CO2": "h__gas__1", "Caligas": "h__gas__2"},
        "device_gas": {"CO2": "CO2", "Caligas": "HELAO_mix"},
        "total_flow_sccm": 20.0,
        "composition": {"CO2": 0.9, "O2": 0.01, "Ar": 0.09},
    }
    assert stream_from_samples_in([cell]) is None


def test_mfc_name_maps_legacy_ar_names():
    assert mfc_name("Caligassecond") == "Ar"
    assert mfc_name("CALIBRATIONMFCSECOND") == "ARMFC"
    assert mfc_name("CO2") == "CO2"
```

   Add one fallback test per changed analysis entry point. Feed it a CA action dict whose `samples_in` has no stream plus the existing `set_flowrate` fixture that the package's tests already use, and assert that the flows equal the fixture's values (copy the expected numbers from that fixture's existing assertions, not from a new run).

- [ ] **Step 2: Run and confirm they fail (`NameError`/`ImportError`).**
- [ ] **Step 3: Apply recipes 1–3.**
- [ ] **Step 4: Run the package tests plus `run_tests.py --filter helao/deploy/<d>`.** Expected: PASS, and no file outside `baseline.fail` failing. Before running, confirm `HELAO_SOURCES_ROOT` points into `$JOB` (run.sh sets it). After running, check that `ls -la --time-style=+%s` of any production path these modules default to is unchanged. Do this over ssh on note1, never through the local mount.
- [ ] **Step 5: Commit per deployment** (same commands as Task 15, Step 5), message `feat(ecms): read gas streams from samples_in with set_flowrate fallback`, or `feat(config): cylinder positions and MFC gas keys` for config-only repos.

---

### Task 17: Full sweep across all repos

- [ ] **Step 1: Run the sweep and watcher** (Task 0 Steps 3–4) to `$JOB/final.log`/`$JOB/final.done`.
- [ ] **Step 2: Compare**

```bash
grep -E '^  (FAIL|TIMEOUT) ' "$JOB/final.log" | awk '{print $2}' | sort > "$JOB/final.fail"; comm -13 "$JOB/baseline.fail" "$JOB/final.fail"
```

Expected: no output. Any line is a regression; fix it in the owning repo's branch and re-run.

- [ ] **Step 3: Record the branch heads for the user**

```bash
git -C "$W" log --oneline unstable..sample-lineage
git -C "$H" log --oneline main..sample-lineage
for d in "$W"/helao/deploy/*/; do b=$(git -C "$d" rev-parse --abbrev-ref HEAD 2>/dev/null); [ "$b" = sample-lineage ] && echo "$d" && git -C "$d" log --oneline -n 20 "$b"; done
```

Nothing is pushed or merged.

---

## Phase 4 — Station verification (user-run, approval-gated)

### Task 18: Golden diffs on three stations

This task is **run by the user, or with the user's explicit go-ahead per station**. It needs live hardware, so it is not done automatically. Merging any branch deploys through note1 autopull, so nothing is merged until the user approves after this task.

- [ ] **Step 1: Before each station run.**
  - Confirm with the user that the station's group is stopped.
  - Unload `cell1_we`, because the positions list changes reset saved custom positions once (Task 13).
  - Check out the `sample-lineage` branches on that station only.
  - Run `setup_env`/`update_env` if needed.
- [ ] **Step 2: PAL station, aliquot sequence.**
  - Capture a candidate for the same scenario as the existing golden under `/mnt/STORAGE/repos/helao/golden-captures/hte/` (see its README index).
  - Diff it with `python -m harness.parity --golden <dir>/golden --candidate <new>`.
  - Expected differences, and only these:
    - `parent_sample_label` present;
    - aliquot samples_out = [remainder part, new assembly, aliquot];
    - status `split` on the old part and assembly;
    - no `dilute`/`dilute_type` in PAL data.
- [ ] **Step 3: ECHE or ANEC station, additions to a cell.**
  - Same procedure.
  - Expected: a same-type addition produces one mixed part with final `partial_molarity` and `dilution_factor` = total/parent; the cell's new assembly has `parent_sample_label` = the old one.
- [ ] **Step 4: ECMS station: cylinders, gas tables, flows.** Do this with a person at the station. Never move hardware unattended.
  - Register the cylinders once, if they are not already registered:
    - CO2, O2 and Ar via `create_gas_sample`/`register_stock`;
    - the calibration mix with `alicat_gas` (its blend or factory gas name);
    - an `air` stock (N2 0.78, O2 0.21, Ar 0.01).
    Put the labels into `ecms3.yml` (`cylinder:` under Caligas = O2, and under CO2/Ar if wanted) and into `ecms3_cal.py` (`CALMIX_CYLINDER`) (N7). Give `headspace_ml` once it is measured (N4).
  - Under `ecms3`, run one CA sequence that flows CO2 and O2. Expected:
    - it starts with `ECMS_sub_load_cylinders`;
    - each bound MFC gets `select_gas` and then a matching `get_gas` readback;
    - every setpoint is `get_gas`, then `archive_flow`, then `set_flowrate`;
    - each stream carries the cylinders' composition, supplier and lot, plus `etc.device_gas`;
    - CA/MS `samples_in` hold the cell assembly and the stream;
    - unload_cell and all-off end the stream (`destroyed`, `cell1_gas` empty). Check that Ar reads 0 sccm after alloff (D9).
  - Abort checks (N5):
    - queue a calibration sequence under `ecms3`; it must stop at `archive_mfc_gas` (role) before any `set_flowrate`;
    - set one Alicat to a wrong gas by hand and start a flow; it must stop at `archive_flow` before the setpoint changes;
    - remove `cylinder:` from Caligas and queue an O2 sequence; it must stop at experiment expansion.
    Record how the orchestrator ends up in each case (stopped, error, or still dispatching). If it keeps dispatching, stop and report to the user: the abort assumption in N5 fails.
  - Move the Caligas inlet to the calibration mix, launch `ecms3_cal` (`./helao.sh ecms3_cal`), and run `ECMS_MS_calibration`. Expected: the blend is selected and reads back as `HELAO_mix` (N3), and the streams carry the mix composition.
  - Static air: `archive_flow(ambient=<air label>)` loads a 0-sccm atmosphere into `cell1_gas`.
- [ ] **Step 5: Add an index row for each new capture to the golden-captures README.** Report the parity results to the user; the user decides on merge.

---

## Self-review (done at planning time; re-run after the rulings)

- **Spec coverage:**
  - §1 model: Task 1; parse table: Task 2; SQLite: Task 5 (`etc` included).
  - §2 domain: Tasks 2–4 (`ambient` in Task 4); errors: Task 3 tests.
  - §3:
    - commit: Task 6;
    - archive driver and gas positions: Task 7;
    - PAL and route retirement: Task 9 (consumer search in Step 7);
    - sample server: Tasks 7, 8, 12;
    - experiment helpers (`alicat_gas`): Task 10;
    - migration: Tasks 11, 15;
    - shared unpacking: Tasks 5, 7.
  - §4 retrieval: Tasks 5, 8; testing: per-task tests, the mutation check (Task 2 Step 5) and the sweeps (Tasks 0, 5, 14, 17); rollout: Task 0 branches and Task 18.
  - §5:
    - streams and checks: Tasks 4, 12;
    - MFC gas actions: Task 12b;
    - config binding, `ecms3_cal`, renames, alloff/unload: Task 13;
    - private analysis and legacy names: Task 16.
  - Unsettled items are listed as N1–N7. Each step that depends on one is marked BLOCKED or user-input.
- **Placeholders:**
  - The private-deployment tasks are written as discovery commands plus exact recipes and test code, by design (privacy).
  - Two config values wait on the user (N7). The `cylinder:` labels and `CALMIX_CYLINDER = None` act as a guard (sequences fail early), not as placeholder code.
  - No TBDs.
- **Type consistency:**
  - `OpResult` fields and `links` triples are used identically in Tasks 2–4, 6, 9 and 12.
  - The `commit` signature `(result, action_uuid, experiment_uuid, timecode)` is used in Tasks 7, 9 and 12.
  - `transfer` signatures match across the port, adapter, shim, route and `Archive.transfer_positions`.
  - `flow`/`archive_flow` params (`position`, `flows`, `reset`, `ambient`, `gas_readback`) match the ECMS emitters.
  - Global-param keys match end to end:
    - `_mfc_gas`: `get_gas` output, then `archive_flow.gas_readback` / `archive_mfc_gas.gas_readback`;
    - `_alicat_gas`: `archive_mfc_gas` output, then `select_gas.gas`.
  - Device names are `CO2`, `Caligas`, `Ar` and server keys `MFC`, `CALIBRATIONMFC`, `ARMFC` in every task.
  - `server_params` is defined in Task 13 Step 2 and used in Step 6.
- **Review Focus:** all five lines have a pinned test in their owning task.
- **Privacy:** no private deployment directory is named; Phase 3 uses `rg -uu` discovery with `base`/`test`/`hte` excluded.
