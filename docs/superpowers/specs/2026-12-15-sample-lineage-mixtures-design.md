# Sample lineage and mixtures: design

Date: 2026-12-15
Status: approved in brainstorming, pending written-spec review

## Goal

Make sample registration in experiment code short and uniform, and make sample
provenance and metadata easy to retrieve. Keep the existing sample schema, adding
only `parent_sample_label` and widening `partial_molarity`. Limit assembly nesting
to one level. Replace the dilute / non-dilute and combine / non-combine branches
with a single rule set for mixtures. Register MFC gas flows as samples, closing
the gas-metadata gap in ECMS.

## Current state (summary)

- A mixture is the parallel string lists `chemical`, `partial_molarity`,
  `supplier`, `lot_number`, plus one `dilution_factor` for the whole sample.
  Mixing two different stocks cannot be represented.
- `update_vol(dilute=...)` (`helao/hexagon/domain/sample_volume.py:33`) branches
  on a flag that is threaded through experiment params (`dilute_liquids`,
  `dilute_gases`, `combine_*`), the archive driver (`_custom_add`), PAL
  (`PalAction.dilute`, `dilute_type`) and `CustomPosition.dilution_allowed()`.
- `source` holds parent labels but is built with `set()`, so order is lost. No
  helper walks lineage. `parent_assembly_label` is declared but never set.
- `AssemblySample.parts` is recursive; three separate walkers flatten it.
- The combine branch of `Archive.new_ref_samples` passes `parts=` to
  `LiquidSample` / `GasSample`, which have no such field; it is silently dropped.
- Experiments hand-build `{"source_liquid_in": LiquidSample(...).model_dump(),
  "dilute_liquids": ..., "combine_liquids": ...}` dicts at many call sites, and the
  archive driver repeats `new_ref_samples` -> set fields -> `create_samples` ->
  `update_samples` in each `_custom_add` branch.

## Rules

These rules replace every `dilute` / `combine` flag.

1. **Addition creates a child.** Adding liquid or gas to a vessel that already
   holds a sample creates a new sample. Its `parent_sample_label` is the vessel's
   previous sample, which becomes `merged`. Its `source` lists the parent first,
   then the added sources in order.
2. **Concentrations are stored final.** `partial_molarity` holds the final
   per-component concentration of the sample, computed by volume weighting.
3. **Assemblies nest one level.** Parts are liquid, gas or solid samples, never
   assemblies. A nested assembly passed in is flattened.
4. **Assemblies are immutable.** Any change to an assembly's parts or part
   volumes creates a new assembly with `parent_sample_label` = the old assembly.
   The old assembly is in the action's `samples_in`; the new one is in
   `samples_out`.
5. **Assembly parts are immutable.** Removing volume from a part creates a new
   part whose parent is the old part. A part label therefore always denotes one
   fixed content and volume.
6. **Free-standing liquid and gas samples reduce in place.** A liquid or gas
   sample that is not an assembly part (reservoir, cylinder, vial, cell) keeps its
   label when volume is drawn from it; its `volume_ml` decreases. Additions to it
   still follow rule 1.

Example: assembly A1 holds solid S and liquid L1 (10 mL). PAL removes 1 mL.
`samples_in` = [A1]. `samples_out` = [L2 (1 mL aliquot, parent A1), L3 (9 mL,
parent L1), A2 (parts S and L3, parent A1)]. L1 and A1 get status `split`.

## Section 1: Data model

### `SampleModel` (`helao/core/models/sample.py`)

- Add `parent_sample_label: str | None = None`: the single direct predecessor (the
  vessel's previous sample, the source of an aliquot, or the old assembly).
  Samples with no predecessor (stock registration, cylinders, plates) have None.
- `source: list[str]` keeps its meaning (all input labels) but is ordered: parent
  first, then additions in the order added, duplicates removed in order.
- `partial_molarity: list[float | str | None]`.
  - Numbers are mol/L for liquid and mole fraction for gas; the unit follows
    `sample_type`.
  - `None` means the chemical is present with unknown concentration (for
    example a solvent). It mixes by presence only.
  - Existing string entries still validate. `mix()` parses numeric strings and
    treats any other string as `None`.
- `dilution_factor` is derived and informational: total volume divided by the
  parent's volume. Nothing reads it to decide behaviour. The -1 sentinel is
  removed. A new sample with no parent has 1.0.
- New `SampleStatus.split`: an assembly part, or an assembly, replaced after a
  removal. `merged` keeps its meaning (the parent of a mixed child);
  `incorporated` stays for samples that became parts and for flattened nested
  assemblies.

### `AssemblySample`

- `parts: list[LiquidSample | GasSample | SolidSample]`. The recursive
  `SampleUnion` forward reference and its `model_rebuild()` recursion are removed.
- A validator flattens any nested assembly passed in, so direct construction
  matches `assemble()` and old records holding nested assemblies still load,
  flattened.
- No per-part volume snapshot field is needed: rule 5 makes each part label's row
  fixed.

### SQLite (`helao/helpers/sample_api.py`)

- Add a `parent_sample_label TEXT` column to the liquid, gas and assembly DDL.
- When a database is opened and the column is missing, run `ALTER TABLE ... ADD
  COLUMN`. Old rows get NULL.
- Solid samples stay read-only from the legacy plate DB and get no column.

### Compatibility

Every change is an added field or a widened type. Old act/exp/prc records, the
S3 `process/{uuid}.json` shape, and `ProcessModel.model_validate` accept both old
and new samples. Old records are not rewritten.

## Section 2: Domain module `helao/hexagon/domain/sample_ops.py`

Pure functions over sample models: no I/O, no database.

### Result type

`OpResult(samples_in, samples_out, updated)`.

- `samples_in` / `samples_out` map directly onto `Action.samples_in` /
  `samples_out`.
- `updated` holds samples changed in place: free sources with reduced volume, and
  parents whose status changed.
- New samples have no `global_label`; labels are assigned at insert
  (`sample_no` = row count + 1). Links between new samples in one result (a
  part's `parent_assembly_label`, a `parent_sample_label` naming another new
  sample) are held as object references and resolved by the persistence layer.

### Operations

1. `draw(src, vol) -> (aliquot, OpResult)`
   - Free liquid or gas (rule 6): `src.volume_ml -= vol` in place; `src` goes in
     `updated`. The aliquot copies the composition and has
     `parent_sample_label = src`. If the remaining volume is <= 0, `src` is
     zeroed and marked `destroyed`.
   - Assembly part (rules 4 and 5): a new remainder part (parent = old part,
     which gets `split`) and a new assembly (parent = old assembly, which gets
     `split`). The aliquot's parent is the old assembly.
2. `combine(dest, aliquot) -> OpResult`, decided by type only:
   - Dest empty: the aliquot becomes the dest sample.
   - Dest is a free sample of the same type: `mix()` makes a child with
     parent = dest and `source = [dest, aliquot's source]`; dest becomes `merged`.
   - Dest is a free sample of another type, or a solid: `assemble([dest, aliquot])`.
   - Dest is an assembly: mix into the part of the same type if one exists,
     otherwise add a part; produce a new assembly with parent = the old assembly.
   - The aliquot is persisted only when it ends up as a sample on its own (empty
     dest, or a new assembly part). When it is mixed in, the child's `source`
     names the original source, so no throwaway rows are written.
3. `transfer(src, vol, dest) = combine(dest, draw(src, vol))`. The common call
   for PAL steps and experiment additions.
4. `mix(a, b) -> sample`
   - Volumes add.
   - Components are keyed by (`chemical`, `supplier`, `lot_number`). For each
     key, moles = sum of concentration x volume over a and b; concentration =
     moles / total volume.
   - `None` concentrations carry over as presence only. If a key is `None` in one
     input and numeric in the other, the result is `None`.
   - `dilution_factor = total volume / volume of a`.
   - Liquid and gas use the same arithmetic (mole fraction mixes by volume for
     an ideal gas).
5. `assemble(parts) -> OpResult`
   - Flattens one level: nested assemblies become `incorporated` and their labels
     go in `source`.
   - Two parts of the same liquid or gas type are mixed into one part.
   - Parts become `incorporated`, with `parent_assembly_label` set.

### Errors

`ValueError` on a draw volume <= 0, a draw larger than the source volume, or a draw
from a solid. The driver turns it into an action error. Nothing is clamped
silently.

## Section 3: Integration

### Persistence: one commit path

`Archive.commit(result: OpResult)` in
`helao/deploy/hte/servers/sample/archive_driver.py`:

- inserts new samples in dependency order (parts before their assembly), assigns
  labels and resolves the cross-links;
- runs `update_samples` on `updated`;
- returns `samples_in` / `samples_out` for the action.

It replaces the repeated `new_ref_samples` -> set fields -> `create_samples` ->
`update_samples` sequence. `create_samples` and `new_ref_samples` remain as thin
wrappers until their last caller is migrated, then are removed.

### Archive driver

- `_custom_add(kind, ...)` becomes: load the position's sample, call `transfer`
  or `combine`, call `commit`, update the position.
- Remove `custom_dilution_allowed`, `CustomPosition.dilution_allowed()` and the
  "reservoirs are never diluted" branch; rule 6 covers them.
- `tray_update_position` and `custom_update_position` lose the `dilute` param.
- The combine branch that passed `parts=` to `LiquidSample` / `GasSample` is
  deleted, which removes that bug.

### PAL (`pal_reconciliation.py`, `pal/models.py`, `sample_shim.py`)

- Each PAL step is one `transfer(src, vol, dest)`.
- Remove `PalAction.dilute`, `PalAction.dilute_type` and the dilution branches in
  reconciliation and apply.
- The RPC payload drops both fields; the receiver ignores them if an old client
  sends them.
- Remove the `PAL_dilute` / `PAL_autodilute` endpoints (stubs that return
  errors) and the commented-out driver methods.

### Sample server actions (`sample_server.py`)

- `archive_custom_add_liquid` / `archive_custom_add_gas` take `source` (a label
  string or a sample dict) and `volume_ml`.
- `dilute_liquids`, `dilute_gases`, `combine_liquids`, `combine_gases` stay
  accepted and are ignored, with a one-time deprecation warning per server
  process. The shim stays because experiments restored from `queues.pck` can
  carry the old params.
- `db_new_samples` accepts numeric `partial_molarity`.

### Experiment-side registration (`helao/deploy/hte/experiments/samples_exp.py`)

- `register_stock(kind, chemicals, volume_ml, supplier=None, lot=None)` where
  `chemicals` is a dict of name to concentration (or `None`). Emits one
  `db_new_samples` action. Used for reservoirs and cylinders.
- `add_to_cell(kind, source, volume_ml, custom)` where `source` is a label. Emits
  one `archive_custom_add_*` action. Experiments no longer build
  `LiquidSample(...).model_dump()` dicts.
- `create_liquid_sample`, `create_gas_sample`, `create_assembly_sample` become
  aliases of `register_stock` / `assemble`.
- Migrate every hte experiment call site and every private-deployment call site to
  the helpers. Each private deployment is changed and committed in its own nested
  repo.

### Shared unpacking

`unpack_samples_helper`, `Archive._unload_unpack_samples_helper` and the PAL
parts walk become one flat loop over `parts`.

## Section 4: Retrieval, testing, rollout

### Retrieval (`helao/helpers/sample_api.py`)

- `get_sample(label)`: looks up by `global_label`, taking the type from the
  label's `__<type>__` segment.
- `lineage(label) -> list[sample]`: iterative walk over `parent_sample_label` to
  a root, with a visited set against cycles. A label not found on this host ends
  the walk and the result is marked partial.
- `composition(label) -> dict[(chemical, supplier, lot), concentration]`: one row
  read (rule 2).
- `assembly_contents(label)`: parts with their volumes, one level.
- Sample server actions `db_get_sample` and `db_lineage` expose these to
  experiments and notebooks.

### Testing

- `helao/hexagon/domain/tests/test_sample_ops.py`: pure, no fixtures. Expected
  values are computed by hand in the test, never by calling `mix()`. Covers:
  - mixing two stocks: per-component concentration, the merge key, `None`
    presence-only, `dilution_factor`;
  - draw from a free sample: label kept, volume reduced, `destroyed` at <= 0;
  - draw from an assembly part: new part (`split`), new assembly, aliquot parent
    = old assembly;
  - every `combine` case;
  - `assemble` flattening nested input;
  - errors on over-draw and on a solid.
- Mutation check: disable the volume weighting in `mix()`; the concentration test
  must fail.
- `sample_api`: the `ALTER TABLE` migration on an old-schema database built in a
  scratch directory (never a production `db_root`), and a `lineage` round trip.
- Archive and PAL tests updated for the new behaviour; a PAL reconciliation test
  for a cell aliquot (assembly in; aliquot and new assembly out).
- Compatibility: existing act/prc record and S3 JSON fixtures still pass
  `model_validate`; a nested-assembly record loads flattened.
- `run_tests.py` across the parent repo and every deployment, compared against a
  baseline taken before the change.

### Rollout

- Parent repo: model, domain module, `sample_api`. hte repo: archive driver, PAL,
  sample server, experiments. Private deployment repos: call sites. One branch
  per repo, from the same base.
- Before merge, golden diffs on one PAL station (aliquot sequence), one
  ECHE/ANEC station (additions to a cell) and the ECMS station (flow streams),
  because sample records change shape.
- Merging to a default branch deploys through note1 autopull, so merges happen
  only after owner approval.

## Section 5: MFC gas flows

### Gap today (hte ECMS)

- Gas identity per MFC is implied by the device name (`CO2`, `Caligas`,
  `Caligassecond`); no experiment calls `set_gas`.
- Flow exists only as the `set_flowrate` setpoint in action_params; ECMS never
  runs `acquire_flowrate`.
- The process gas (CO2 or inert carrier) is never a GasSample, so it has no
  supplier, lot or purity.
- The calibration cylinder is recorded only when `caligas_sample_no` is nonzero
  (a load and immediate unload into `caligas`), and nothing records which
  cylinder feeds which MFC.

### Rules for flows

7. **A flow segment is a stream sample.** Each set of MFC setpoints in force over
   an interval is one GasSample, the stream. Rule 1 (accumulating mix) does not
   apply to flow-through gas.
8. **A stream stores rates, not volume.** `etc.flow_sccm = {cylinder_label:
   sccm}` and `etc.total_flow_sccm`; `volume_ml = 0` marks a flowing sample. The
   segment's duration comes from the timestamps of the next flow action. Cylinder
   volume is not reduced by flows.
9. **A stream is not an assembly part.** It sits in its own custom position
   (`cell1_gas`). Actions that run under it list both the cell assembly and the
   stream in `samples_in`. Dissolved gas in the electrolyte is not modelled.

### Domain

`sample_ops.stream(sources: dict[GasSample, float], prev: GasSample | None) ->
OpResult`, where the float is sccm:

- composition from `mix()` arithmetic with flow as the weight;
- `etc.flow_sccm` and `etc.total_flow_sccm` as above; `volume_ml = 0`;
- `source` = cylinder labels in device order;
- `parent_sample_label = prev`, which becomes `merged`;
- sources at 0 sccm are dropped; if every source is 0, no stream is produced and
  `prev` becomes `destroyed` (gas off).

### Binding a cylinder to an MFC

- MFC server config: each device gets `gas_position: mfc_<device>` and a fallback
  `gas:` name (for example `CO2`, `O2`, `Ar`).
- Sample server config: one reservoir custom position `mfc_<device>` per device.
- Sequence param `cylinders: {device: label}`, loaded at sequence start with
  `archive_custom_load`. It replaces `caligas_sample_no` and `_load_caligas`. The
  old param stays accepted and maps to the `Caligas` device.
- Unbound MFC: the stream records the config `gas:` name as a chemical with
  `partial_molarity` None and supplier None, and a warning is logged. The run
  proceeds; the metadata shows the gap.

### Action

Sample server action `archive_flow(position="cell1_gas", flows={device: sccm})`:

- reads the cylinders at the `mfc_*` positions;
- calls `stream()`, then `Archive.commit`;
- loads the new stream into `cell1_gas`;
- `samples_in` = cylinders and the previous stream; `samples_out` = the new
  stream.

ECMS changes (`helao/deploy/hte/experiments/ECMS_exp.py`):

- `_ecms_mfc`, run at every setpoint change, emits one `archive_flow` with the
  full flow set after its `set_flowrate` actions. A stepped CO2 profile gets one
  stream per step.
- `ECMS_sub_alloff` and `ECMS_sub_normal_state` emit `archive_flow` with all
  flows at 0.
- Delete `ECMS_sub_load_gas` (unused, and it passes `volume_ml` to
  `archive_custom_load`, which does not accept it).
- CA and MS actions take `cell1_gas` into `samples_in` through the existing
  query-sample pattern.

### Analysis (private deployments)

- FE and calibration analysis read composition and `total_flow_sccm` from the
  stream in `samples_in`.
- Archived runs fall back to the current paths (`set_flowrate` params,
  `caligas_sample_no`).
- Private deployments that reuse the ECMS pattern migrate the same way.

### Testing

- `stream()`: hand-computed flow-weighted mole fractions for CO2 plus an O2
  cylinder; zero-flow sources dropped; the all-off case.
- `archive_flow` round trip on a scratch database.
- The ECMS station golden diff (see Rollout) covers flows.

### Out of scope

- Backfilling `parent_sample_label` into existing databases or records.
- Measured flow readback (`acquire_flowrate` during ECMS). Streams use setpoints;
  readback can be added on top later.
- Integrating stream volume or reducing cylinder volume for flows.
