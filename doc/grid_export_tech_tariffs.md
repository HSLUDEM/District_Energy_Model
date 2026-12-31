# Feed-in tariffs per technology (grid_export → tech_tariffs)

*District Energy Model (DEM), 2 December 2026. Branch `feature/tech-feed-in-tariffs`; tariff factor added on 31 December 2026 (branch `feature/tech-tariff-factor`). The feature applies to optimisations only. The PDF is generated from the Markdown file with `md_to_pdf.py` (DEM pre-processing, `doc/`).*

<!-- FOOTER: DEM – Feed-in tariffs per technology (grid_export → tech_tariffs) -->
<!-- PDF_TITLE: DEM: Feed-in tariffs per technology -->

## 1. Problem

In the optimisation, all electricity that a municipality exports leaves through one technology, `grid_export`, which has one tariff. Every local producer feeds the same electricity node (`X1`), and `grid_export` takes electricity from that node. The model therefore cannot tell which technology produced an exported kWh. Every exporter gets the same tariff: if the tariff is set to the PV feed-in remuneration, local wind, CHP plants and batteries get the PV premium as well.

Before this feature, electricity could leave the system in two ways:

| Route | Used by | Revenue | CO2 credit | Limited by the grid connection |
|---|---|---|---|---|
| Pooled: X1 → `power_line` → Grid_Connection_Node → `grid_export` | All electricity on X1: PV, wind (after `wind_power_unit`), hydro, all CHPs, batteries | One tariff (`grid_export`) | Yes | Yes (`grid_supply` `kW_max`) |
| Direct: Calliope `export_carrier` of the technology | PV rooftop and alpine, wind, hydro, `anaerobic_digestion_chp`, `wood_gasification_chp` | `export_subsidy` (0 by default) | No | No |

Both routes remain. The feature adds exits with their own tariff to the pooled route.

## 2. Concept

`grid_export` is split into several **exits** at the grid connection node. Each exit has its own tariff:

- the **general exit** `grid_export`, at the **default tariff** (the existing `grid_export` tariff settings). All exports without their own tariff use it, e.g. batteries;
- one exit `grid_export_<tech>` for each technology listed in `tech_tariffs`, at that technology's tariff.

One rule ties each technology exit to its technology: **in every hour, the exit of a technology cannot carry more than that technology delivers to the system in the same hour.** The limits in the diagram (≤) apply per hour. Anything above that, for example battery discharge, has to use the general exit.

```
PV ──────┐                   ┌─► grid_export_solar_pvrooftop  PV tariff       ≤ PV generation
Wind ────┤                   ├─► grid_export_wind_power       wind tariff     ≤ wind generation
CHP ─────┼─► X1 ─► power_line┤
Battery ─┘                   └─► grid_export                  default tariff  (all other)
```

Example hour, with a PV tariff of 0.08 and a default tariff of 0.04 CHF/kWh: PV produces 40 kWh, the battery discharges 60 kWh, local demand is 20 kWh, so 80 kWh are exported. At most 40 kWh can use the PV exit (paid at 0.08); the other 40 kWh use the general exit (paid at 0.04). The battery does not get the PV tariff.

The rule only caps the exits. It does not create or remove energy: Calliope's energy balance at every node and hour includes all exits, as it did with the single `grid_export`. The total export is still everything that crosses the grid connection.

## 3. Formulation

For each technology *k* with its own tariff and each timestep *t* (custom constraint `grid_export_<k>_limit_constraint`):

```
F_k(t) <= sum_i P_k,i(t) - sum_i X_k,i(t)
```

- `F_k(t)`: export through the exit `grid_export_<k>` (Calliope `carrier_con`, sign reversed);
- `P_k,i(t)`: electricity generation of the Calliope techs *i* of technology *k* (`carrier_prod`, carrier `electricity`);
- `X_k,i(t)`: their direct export (`carrier_export`, the unpaid route in Section 1).

The export terms in the objective are:

```
monetary:  - tau_0(t) * F_0(t) - sum_k tau_k(t) * F_k(t)
CO2:       - c(t) * (F_0(t) + sum_k F_k(t))
```

`F_0` is the general exit, `tau_0` the default tariff, `tau_k` the tariff of technology *k*, and `c` the CO2 intensity of `grid_export`. The tariff of technology *k* is its input tariff `tau_in,k` (constant or hourly) multiplied by a dimensionless **tariff factor** `a_k >= 0`:

```
tau_k(t) = a_k * tau_in,k(t)          (a_k = 1 by default)
```

The factor scales the level of the tariff in every hour and keeps the shape of its profile. Each technology has its own factor; the default tariff `tau_0`, the CO2 credit and the hourly limit of the exit do not depend on it. It is meant for scenarios and sensitivity studies in which the remuneration is varied without changing the tariff data.

All exits get the same CO2 credit, because the credit depends on the grid electricity that is replaced, not on the producer.

Calliope techs of each technology (`GRID_EXPORT_TECH_MATCH` in `dem_calliope.py`):

| DEM technology (key) | Calliope techs |
|---|---|
| `solar_pvrooftop` | `solar_pvrooftop_installation_<i>_occupied` and `_unoccupied` |
| `solar_pvalpine` | `solar_pvalpine_installation_<i>_occupied` and `_unoccupied` |
| `wind_power` | `wind_power_unit` (output of the wind conversion; direct wind export does not pass it) |
| `hydro_power` | `hydro_power` |
| `anaerobic_digestion_chp` | `anaerobic_digestion_chp` |
| `wood_gasification_chp` | `wood_gasification_chp` |
| `chp_gt` | `chp_gt_new` |
| `gas_turbine_cp` | `gas_turbine_cp_exist` |
| `steam_turbine` | `steam_turbine_exist` |
| `waste_to_energy` | `waste_to_energy_exist` |

Storages (e.g. `bes`) cannot have their own tariff: they export at the default tariff. National generation cannot be exported at all (Section 6.3).

## 4. Inputs

New key `tech_tariffs` in `grid_export`, empty by default. One entry per technology:

| Key | Values | Default |
|---|---|---|
| `tariff_mode` | `'const'` or `'file'` | `'const'` |
| `constant_tariff_CHFpkWh` | Tariff [CHF/kWh] (`'const'`) | required for `'const'` |
| `tariff_timeseries_filepath` | `.feather` (first column) or `.npy` file with hourly values [CHF/kWh] (`'file'`) | required for `'file'` |
| `tariff_factor` | Factor applied to the tariff [-], number >= 0 (both modes) | `1.0` |

Example (YAML configuration):

```
grid_export:
  constant_tariff_CHFpkWh: 0.03   # default tariff (batteries, techs without own tariff)
  tech_tariffs:
    solar_pvrooftop:
      constant_tariff_CHFpkWh: 0.08
    wind_power:
      tariff_mode: file
      tariff_timeseries_filepath: /path/to/wind_feed_in.feather   # 8760 values
      tariff_factor: 1.2            # optional: tariff of the file + 20 %
```

- A relative `tariff_timeseries_filepath` of `tech_tariffs` is relative to `root_dir` (the default tariff of `grid_export` keeps the working directory). The file must contain 8760 values.
- `tariff_factor` works like `tariff_factor` of `grid_supply`, but per technology. It is not applied to the default tariff of `grid_export`. All checks in Section 7 and the revenue in the results use the tariff after the factor.
- Rooftop PV can also be split by plant size class: the keys `solar_pvrooftop_small`, `solar_pvrooftop_medium` and `solar_pvrooftop_large` stand for the rooftop PV of the roof groups with small, medium and large roof faces (existing PV: small). Each gets its own exit; they cannot be combined with `solar_pvrooftop`. See doc/pv_rooftop_feed_in_tariffs.pdf.
- The other `grid_export` settings keep their meaning: `tariff_mode`, `constant_tariff_CHFpkWh` and `tariff_timeseries_filepath` set the default tariff; `co2_intensity_mode` and the related keys set the CO2 credit of all exits.
- With an empty `tech_tariffs`, the model is the same as before; results are identical (Section 8).
- If a listed technology is not deployed, a warning is printed and its tariff is not used.
- An unknown technology, an unknown key, a missing tariff or an invalid `tariff_factor` stops the run with an error.

## 5. Results

- `f_e`: total export, the sum of all exits (as before);
- `f_e_default`: export through the general exit;
- `f_e_<tech>`: export through the exit of each technology with its own tariff.

The split columns and their annual sums (`_yr`) exist only if `tech_tariffs` is set. The cost module (`Kostenmodul`) books the revenue of all exits under `grid_export` (`energy_costs` = minus the sum over all exits of export × tariff). The built-in comparison of the optimiser's totals with the cost module covers it.

`v_e_<tech>_cons` and `v_e_<tech>_exp` keep their meaning. After an optimisation, `v_e_<tech>_exp` is the direct (unpaid) export only, and `v_e_<tech>_cons` also contains the electricity of that technology that is exported through the grid. The paid export of a technology with its own tariff is in `f_e_<tech>`.

## 6. Expected behaviour

### 6.1 How much is exported, and which exit is paid

Two things happen in each hour:

1. **How much is exported** is decided as before: local use first (demand, heat pumps, storage), and only the surplus is exported.
2. **Which exit is paid for it** is bookkeeping: the optimiser fills the best-paid exit first, up to that technology's generation in that hour, then the next one, and the rest goes to the general exit.

Example: the surplus is 50 kWh, PV produced 40 kWh at 0.10 and wind 30 kWh at 0.05. Then 40 kWh are booked at the PV tariff, 10 kWh at the wind tariff, and nothing at the default tariff. The bus does not tell which unit produced which kWh.

### 6.2 No swap of local use for import

The model would export a technology's generation and import electricity in its place only if that pays off. Exporting 1 kWh more at the technology tariff and importing 1 kWh more costs:

```
grid_supply tariff - feed-in tariff   (+ CO2 weight × (import CO2 intensity - export CO2 credit))
```

With a feed-in tariff of 0.08 CHF/kWh and an import tariff of about 0.28 CHF/kWh, each swapped kWh loses 0.20 CHF, so the optimiser does not swap. The swap pays off only in hours in which a feed-in tariff is at or above the import price. This can happen with hourly tariff files or with a premium above the retail tariff. Warning (1) in Section 7 reports such hours.

With a storage or a flexible demand, the import does not have to happen in the same hour. Electricity imported in a cheap hour can be stored (or demand shifted to that hour), and the technology's generation exported in another hour. This swap pays off if the feed-in tariff is at or above the import price of some other hour (minus the storage losses). Warning (1b) reports the hours in which the tariff is at or above the lowest import tariff of the period. With a constant import tariff, (1b) adds nothing to (1).

### 6.3 National generation

With national generation (`national_generation`), the existing binary constraints allow either export or national generation and grid import in each hour in which national generation is available, never both. All exits count as export in these constraints. In those hours, "export PV, import in its place" is impossible by construction, whatever the tariffs.

### 6.4 What changes compared with one tariff for all

- **PV:** if PV keeps the tariff it had before, its behaviour does not change.
- **Batteries:** they export at the default tariff only. Storing PV and selling it later earns the default tariff; storing PV for the evening still pays, because it avoids an import.
- **Wind and CHPs with lower tariffs:** their exports are worth less, so CHPs run less just to export, and the optimiser may build less wind.

### 6.5 A tariff below the default tariff has no effect

The rule only caps a technology exit. If the tariff of a technology is below the default tariff, the technology exports through the general exit at the higher default tariff. The default tariff should therefore be what any producer gets (e.g. a market reference price), with technology tariffs at or above it. Warning (2) in Section 7 reports such hours.

## 7. Checks and warnings

| Check | When | Condition | Reaction |
|---|---|---|---|
| (1) | Before each optimisation | A technology tariff is at or above the `grid_supply` tariff in some hour (same hour compared) | Warning with the number of hours and the largest difference |
| (1b) | Before each optimisation, only if a storage or flexible demand is part of the optimisation | A technology tariff is below the `grid_supply` tariff of the same hour, but at or above the lowest `grid_supply` tariff of the period, in some hour | Warning with the number of hours, the lowest tariff and the storages |
| (2) | Before each optimisation | A technology tariff is below the default tariff in some hour | Warning with the number of hours and the largest difference |
| (3) | After each optimisation | A technology exports through its own exit while electricity is imported from the grid in the same timestep (above 0.1 kWh) | Warning with the number of timesteps and the energy (the smaller of export and import, summed) |
| – | Start of the run | `tech_tariffs` is set in a simulation | Warning: only used in optimisations |
| – | Before each optimisation | A listed technology is not deployed | Warning: its tariff is not used |
| – | Start of the run | Unknown technology or key, missing tariff, unknown `tariff_mode`, `tariff_factor` that is not a finite number >= 0 | Error |

Warnings (1), (1b), (2) and (3) do not stop the run. Storages and flexible demands for (1b) are those that can shift electricity use in time, directly or through heat pumps, power to gas or hydrogen: `bes`, `tes`, `tes_decentralised`, `tes_sites`, `gtes`, `hes`, building inertia flexibility and EV flexibility. (1b) ignores storage losses, so it can also report hours in which a swap does not pay off after the losses.

## 8. Tests

Allschwil (2762), Gurobi 12.0.3, Calliope 0.6.10. Optimisations over 7 days (January) unless noted. Default tariff 0.06 CHF/kWh; `grid_supply` tariff 0.280 CHF/kWh (municipal tariff). In the base case, 3,631 kWh are exported, in hours with a wind surplus.

| Case | Setting | Result |
|---|---|---|
| No `tech_tariffs`, optimisation | – | Identical to `main` in every hourly column; monetary 1,007,072.13 CHF and CO2 285,873.02 kg as on `main` |
| No `tech_tariffs`, simulation, 365 days, PV integration | – | Identical to `main` in every hourly column and in the costs |
| Wind tariff = default | wind 0.06 | Objective unchanged; all export through the general exit |
| Wind tariff below default | wind 0.02 | Warning (2); objective unchanged; wind exit 0 |
| Premium | PV, wind and hydro 0.10; `chp_gt` 0.10 (not deployed) | Warning for `chp_gt`; objective 145.23 CHF lower = 0.04 × 3,630.9 kWh; hourly export and import equal to `main` (max. difference 1e-12 kWh); wind exit 3,528.3 kWh, PV exit 102.6 kWh, general exit 0 |
| Premium above import tariff | wind 0.40 | Warnings (1) and (3); all wind generation (569,288.5 kWh) exported, import 565,658 kWh higher; the exit is at its limit in 147 of 168 hours |
| Cheap night import and battery | `grid_supply` 0.03 CHF/kWh from 0 to 6 h, 0.29 otherwise; battery capex 1 CHF/kWh; default 0; PV 0.10 | Warnings (1) (42 of 168 hours, the night) and (1b) (126 hours, the day). All PV generation (30,166.7 kWh) is booked as exported at the PV tariff; daytime demand is covered by the battery, charged with night import. Warning (3) does not fire, because import and export happen in different hours |
| Same, PV tariff only by day | As above, but PV tariff 0.10 from 6 to 24 h and 0 at night (file) | Warning (1) does not fire (the PV tariff is below the import tariff in every hour); warning (1b) fires (126 hours). Same result as above: all PV generation is booked as exported, and the battery covers daytime demand with night import |
| Same, without storage | As above, `bes` not deployed | No warning (1) or (1b). No swap: only the PV surplus (102.6 kWh) uses the PV exit |
| Constant import tariff with battery | Premium case above (`bes` deployed by default) | No warning (1b): the lowest import tariff equals the import tariff of every hour |
| National generation | nuclear, run-of-river, waste; PV and wind 0.10 | Export in 2 hours, with no national generation and no grid import in them; no warnings of the national generation checks |
| Direct PV export | PV `export_subsidy` 0.2, PV tariff 0.10 | PV surplus (102.6 kWh) exported directly at 0.2; PV exit 0; limit holds |
| Pareto front | wind 0.10, `N_pareto` 2, 3 days | Runs; the comparison of optimiser and cost module passes at each point |
| Invalid inputs | `bes`, unknown key, missing tariff | Errors with the allowed technologies or keys |

In all optimisations, the exits add up exactly to `f_e`, no exit exceeds its technology's delivered generation in any hour (largest excess ≤ 0 kWh), and the optimiser's monetary and CO2 totals equal the cost module.

### Tariff factor

Full-year optimisations (8,760 h), 31 December 2026, Gurobi with 8 threads. The code before the change (`main`) is compared with the code after it. For the comparison with factors, the old code gets the tariffs already multiplied by the factors (scaled tariff files or constants), so both must give the same result. DEM/OREES configuration: PV factors 0.8 (small), 1.2 (medium) and 1.5 (large) on the 2025 tariff files, default tariff 0.

| Comparison | Configuration | Municipality | Result |
|---|---|---|---|
| No `tariff_factor`, old and new code | DEM/OREES 2035 | Suchy (5929), Breitenbach (2613) | Identical |
| `tariff_factor` 1.0 and old code without factor | DEM/OREES 2035 | Suchy | Identical |
| Factors 0.8 / 1.2 / 1.5 and old code with scaled files | DEM/OREES 2035 | Suchy, Breitenbach | Identical |
| Factors 0.8 / 1.2 / 1.5 and old code with scaled files | DEM/OREES 2050 | Suchy | Identical |
| Constant tariffs with factors (PV 0.08 × 1.25, wind 0.10 × 0.8, default 0.03) and old code with 0.10 and 0.08 | DEM default inputs | Allschwil (2762) | Identical |

"Identical" means: no difference in any hourly result column and in any optimised capacity, and the same objective; the reported costs agree within 1e-15 (relative, rounding). All runs ended with the solver status `optimal`, and the exits add up to `f_e` within 1e-11 kWh in every hour.

Effect of the factors (DEM/OREES 2035, annual values):

| | Suchy, no factor | Suchy, factors | Breitenbach, no factor | Breitenbach, factors |
|---|---|---|---|---|
| Export, small [MWh] | 1,442.7 | 884.1 | 4,276.7 | 2,071.3 |
| Export, medium [MWh] | 487.9 | 985.3 | 3,508.3 | 3,663.9 |
| Export, large [MWh] | 676.1 | 1,584.7 | 756.8 | 3,796.2 |
| Export, total [MWh] | 2,606.6 | 3,454.0 | 8,541.8 | 9,531.4 |
| Export revenue [CHF] | 157,457 | 249,468 | 492,874 | 665,082 |
| Monetary total [CHF] | 870,735 | 831,807 | 9,399,402 | 9,296,381 |

The export moves from the class with the lower factor to the classes with the higher factors, as expected.

Checks without optimisation: tariff with and without factor in both modes, other entries, default tariff and CO2 intensity unchanged, factor applied only once when a scenario updates the technology, revenue in the cost module, warnings (1) and (2) based on the scaled tariff, configuration by Python dictionary and YAML, and errors for invalid factors (negative, text, boolean, empty, not a number, infinite). Not tested with a factor: Pareto fronts and technologies other than rooftop PV and wind power; they use the same tariff time series.

## 9. Limits

- **Hourly bound, not tracing.** The rule compares amounts per hour. In an hour with PV generation, the optimiser may book PV as exported and cover local demand from the battery. A meter at the grid connection could not tell the difference either.
- **Swaps through storage.** If import is cheaper than a technology tariff in some hours, the optimiser can store cheap import and book the technology's generation of other hours as exported (tests "Cheap night import and battery"). The result check (3) only sees import and export in the same hour and does not detect this. The check before the optimisation (1b) warns about it; it is conservative (storage losses are ignored).
- **Tariff factor.** The factor scales the whole tariff, including any minimum remuneration contained in it. With a factor below 1, the tariff can fall below such a minimum (e.g. 6.00 Rp./kWh for PV below 30 kW in the 2025 files). A factor also shifts the tariff relative to the default tariff and the import tariff, so that Sections 6.2 and 6.5 can apply although they do not at a factor of 1.
- **Simulations.** Simulations do not pay for exports at all, before and after this feature: `grid_export` `f_e` is only set from optimisation results. Confirmed in a 365-day simulation of Allschwil with PV integration: rooftop PV exports 30.5 GWh, `f_e` is 0 and the revenue is 0 CHF (about 1.83 MCHF at 0.06 CHF/kWh). This is a separate fix.
- **Direct export route.** The direct route (`export_carrier`, `export_subsidy`) is unchanged. It bypasses the grid connection limit (`grid_supply` `kW_max`), as before.
- **Reporting.** After an optimisation, `v_e_<tech>_cons` still contains the technology's electricity exported through the grid (Section 5).

## 10. Implementation

| File | Change |
|---|---|
| `techs/dem_tech_grid_export.py` | `TECH_TARIFF_TECHS`, input check `check_tech_tariffs` (incl. `tariff_factor`), tariff time series per technology (`_load_tech_tariff`: constant or file, multiplied by `tariff_factor`; the only place where the factor is applied, so that the optimiser, the cost module and the warnings use the same tariff), export per exit (`update_f_e_exits`, `get_f_e_default`, `get_f_e_tech`), revenue over all exits (`get_energy_costs`), result columns, warnings (1), (1b) and (2) (`get_tariff_warnings`) |
| `dem_calliope.py` | `GRID_EXPORT_TECH_MATCH`; one exit per technology (`grid_export_<tech>`, tariff column `tariff_timeseries_<tech>` in the time series `grid_export`); flows of the limit (`__get_grid_export_tech_flows`); storages and flexible demands for warning (1b) (`__get_storages_and_flexibilities`); results per exit; warning (3) (`__check_grid_export_tech_results`); export of all exits in the national generation check |
| `dem_calliope_cc.py` | Constraint `grid_export_tech_constraints`; `get_electricity_export_flows` returns all exits (used by the national no-export constraint) |
| `dem_helper.py` | `check_grid_inputs`: warning if `tech_tariffs` is set in a simulation |
| `input_files/inputs.py` | `grid_export` → `tech_tariffs: {}` with a commented example |
