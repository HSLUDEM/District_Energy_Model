# Local use and export per generator

How DEM splits the generation of each local generator into local use and export (`electricity_export_allocation`).

## 1. Why a rule is needed

In each hour, DEM knows how much electricity is generated, used and exported in total. All generators deliver to the same local grid, so the model does not tell which generator's electricity is exported. A rule is needed to report local use and export per generator.

The rule is bookkeeping. It does not change total export, import, storage operation, the optimisation or its costs. The same rule is used in simulations and optimisations.

## 2. Input

```
electricity_export_allocation:
  method: merit_order   # or pro_rata
  merit_order:
    - solar_pvrooftop
    - solar_pvalpine
    - wind_power
    - biomass
    - hydro_power
```

| Method | Rule |
|---|---|
| `merit_order` (default) | The first technology in the list is used locally first. The last one is exported first, up to its generation, then the one before it, and so on. |
| `pro_rata` | Every generator exports the same share of the electricity it can still deliver in that hour: its generation minus its direct export and minus the export through its own exit (see section 4). `merit_order` is not used. |

Example: PV generates 80 kWh, wind 50 kWh, and the local use is 100 kWh. The surplus of 30 kWh is exported.

| Method | PV export | Wind export |
|---|---|---|
| `merit_order` (PV before wind) | 0 kWh | 30 kWh |
| `pro_rata` | 18.5 kWh | 11.5 kWh |

Without direct export and own exits, `pro_rata` gives the same share of the generation for all generators (here 23 %). With them, the shares differ. Example: 20 of the 80 kWh PV leave through an own exit, and 30 kWh leave through the general exit. PV can still deliver 60 kWh and wind 50 kWh, so each exports 27 % of this through the general exit. In total, PV exports 36.4 kWh (45 % of its generation) and wind 13.6 kWh (27 %).

- The two biomass CHP plants (anaerobic digestion and wood gasification) are one generator (`biomass`) in the list. The export of `biomass` is always split between them pro rata, also with `merit_order`.
- Deployed generators of the default list must be listed in `merit_order`; otherwise the run stops with an error. This also applies if `method` is `pro_rata`.
- Keep all five technologies of the default list in `merit_order` and only change their order. A technology with `deployment: False` is not checked, but in simulations its existing plants still generate electricity. If it is not listed, it is exported first, without a message.
- `chp_gt`, `gas_turbine_cp`, `steam_turbine` and `waste_to_energy` can be added to the list. If they are not listed, they are exported first.
- The setting also applies to the base scenario.

## 3. Result columns

`<gen>` is `pvrooftop`, `pvalpine`, `wp`, `bm` or `hydro`.

| Column | Content |
|---|---|
| `v_e_<gen>` | Generation |
| `v_e_<gen>_cons` | Local use: generation minus export. Includes electricity that charges storages (see section 6) |
| `v_e_<gen>_exp` | Total export, direct and through the grid |
| `v_e_<gen>_exp_direct` | Part of the export that does not go through the grid connection (`export_carrier`). It earns no feed-in tariff, only the `export_subsidy`, if one is set. |
| `f_e` | Total export through the grid connection |
| `f_e_default`, `f_e_<tech>` | `f_e` per exit (only with `tech_tariffs`, see doc/grid_export_tech_tariffs.md) |
| `f_e_other` | Part of `f_e` that is not in any `v_e_<gen>_exp`: batteries, gas turbines, steam turbines and waste incineration |
| `v_e_<plant>_cons` | Local use of the gas turbines, the steam turbine and waste incineration. Their export, `v_e_<plant>` minus `v_e_<plant>_cons`, is part of `f_e_other` |

`<plant>` is `chpgt` (small gas turbine CHP), `gtcp` (central gas turbine), `st` (steam turbine) or `wte` (waste incineration). The steam turbine is also reported by steam source: `st_gtcp` (steam of the central gas turbine) and `st_wbsg` (steam of the wood boiler). Both have the same share of local use in each hour. These plants only generate in optimisations. If nothing is exported through the grid, their local use is equal to their generation.

In every hour:

```
v_e_<gen> = v_e_<gen>_cons + v_e_<gen>_exp
f_e       = sum of (v_e_<gen>_exp - v_e_<gen>_exp_direct) + f_e_other
f_e_other = sum of (v_e_<plant> - v_e_<plant>_cons) + export of batteries
```

The total electricity export is the sum of all `v_e_<gen>_exp` plus `f_e_other`. Do not add `f_e` to `v_e_<gen>_exp`: this would count the export twice.

In simulations, `f_e` is always zero and all export is direct: `v_e_<gen>_exp_direct` = `v_e_<gen>_exp`.

## 4. Export through the grid in an optimisation

After the optimisation, `f_e` is assigned to the generators in this order:

1. **Exits with their own tariff** (`tech_tariffs`): the export through the exit of a technology belongs to this technology. The rule is only needed to split it among the units of the technology (PV installations, e.g. roof groups).
2. **General exit** (`f_e_default`): split among all generators with the chosen method, up to the generation that is still available, i.e. generation minus direct export and minus the export through the own exit.
3. **Rest**: goes to `f_e_other`.

Batteries cover local use before the generators do. Battery electricity therefore counts as exported only if the export exceeds the available generation of all generators.

## 5. Differences from earlier versions

Before this change, optimisation results had only the direct export in `v_e_<gen>_exp`. Electricity exported through the grid was included in `v_e_<gen>_cons`, i.e. it was reported as local use.

- To correct older files: `v_e_<gen>_exp` in an old file is `v_e_<gen>_exp_direct` in a new file. The export of a technology with its own tariff is in `f_e_<tech>`. The split of `f_e_default` is not in old files.
- Files with the column `f_e_other` have the new definition.
- Plots of older results: the electricity balance shows the whole export through the grid as 'Other exported electricity', and the Sankey diagram shows it as export. The annual bar chart of an older Pareto front (`opt<N>_heat_electricity_yr`) still contains exported electricity. A warning is printed in both cases. The split into local use and export requires a new run.
- `scenario_battery_plus_thermal_energy_storage` → `electricity_supply_order` was removed. `electricity_export_allocation` → `merit_order` replaces it; remove the old key from configuration files.
- Simulation results with the default settings are unchanged.

## 6. Limits

- The assignment is a convention, not a measurement. If the export per generator matters for a result, state the method.
- The rule looks at each hour separately and does not follow electricity through a battery. PV electricity that charges a battery at noon and is exported in the evening counts as local use of PV at noon and as `f_e_other` in the evening. With batteries that export, `v_e_<gen>_cons` is therefore higher than the electricity that is finally used in the municipality. Example (Saint-Brais, full year, battery and higher feed-in tariff in the evening): `v_e_<gen>_cons` of PV and wind is 7,527 MWh, but 4,572 MWh of this are exported later by the battery.
- For the self-consumption of a municipality with batteries, use the total export: total generation minus the sum of all `v_e_<gen>_exp` and `f_e_other`. This includes the storage losses. It cannot be split by generator.
- An `export_subsidy` is paid for direct export only, as in the optimisation. In simulations, all export is direct. If the generators have different subsidies, the choice of method and order therefore changes the subsidy revenue of a simulation, but not of an optimisation.
- National generation does not take part in the split, because it is never exported: in an optimisation, a municipality cannot use national generation and export electricity in the same hour; in a simulation, national generation only covers demand that local generation does not cover.

## 7. Implementation

| File | Content |
|---|---|
| `dem_energy_balance.py` | `allocate_export` (the rule), `get_local_electricity_mix` (simulations), checks (1), (2) and (14) in `electricity_balance_test` |
| `dem_calliope.py` | `__allocate_grid_export` (optimisations) |
| `dem_helper.py` | `check_electricity_export_allocation` (input check) |
| `dem_constants.py` | `EXPORT_ALLOCATION_METHODS`, `EXPORT_GENERATORS`, `EXPORT_GENERATORS_OTHER` |
| `techs/` | `v_e_<gen>_exp_direct` of the generators, `v_e_<plant>_cons` of the other plants, `f_e_other` of `grid_export` |
| `dem_output.py` | Electricity balance: export per generator and 'Other exported electricity' (`f_e_other`); Sankey export; annual bar chart `heat_electricity_yr`: shares of the local use (`_cons`) of all generators and plants ('Gas turbine CC': `gtcp` and `st_gtcp`; 'Wood CHP': `st_wbsg`), the used national generation (one bar per national generator), the grid import and the unmet demand. `is_older_export_result` and `add_f_e_other_to_older_result` for older results |
| `dem.py` | `load_pareto_monetary_co2`: warning if an older Pareto front is loaded |

<!-- PDF_TITLE: DEM: Local use and export per generator -->
<!-- FOOTER: DEM – local use and export per generator -->
