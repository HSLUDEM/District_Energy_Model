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
| `pro_rata` | Every generator exports the same share of its generation in that hour. `merit_order` is not used. |

Example: PV generates 80 kWh, wind 50 kWh, and the local use is 100 kWh. The surplus of 30 kWh is exported.

| Method | PV export | Wind export |
|---|---|---|
| `merit_order` (PV before wind) | 0 kWh | 30 kWh |
| `pro_rata` | 18.5 kWh | 11.5 kWh |

- Deployed generators of the default list must be listed in `merit_order`; otherwise the run stops with an error. This also applies if `method` is `pro_rata`.
- `chp_gt`, `gas_turbine_cp`, `steam_turbine` and `waste_to_energy` can be added to the list. If they are not listed, they are exported first.
- The setting also applies to the base scenario.

## 3. Result columns

`<gen>` is `pvrooftop`, `pvalpine`, `wp`, `bm` or `hydro`.

| Column | Content |
|---|---|
| `v_e_<gen>` | Generation |
| `v_e_<gen>_cons` | Local use: generation minus export |
| `v_e_<gen>_exp` | Total export, direct and through the grid |
| `v_e_<gen>_exp_direct` | Part of the export that does not go through the grid connection (`export_carrier`). It earns no feed-in tariff, only the `export_subsidy`, if one is set. |
| `f_e` | Total export through the grid connection |
| `f_e_default`, `f_e_<tech>` | `f_e` per exit (only with `tech_tariffs`, see doc/grid_export_tech_tariffs.md) |
| `f_e_other` | Part of `f_e` that is not in any `v_e_<gen>_exp`: batteries, gas turbines, steam turbines and waste incineration |

In every hour:

```
v_e_<gen> = v_e_<gen>_cons + v_e_<gen>_exp
f_e       = sum of (v_e_<gen>_exp - v_e_<gen>_exp_direct) + f_e_other
```

The total electricity export is the sum of all `v_e_<gen>_exp` plus `f_e_other`. Do not add `f_e` to `v_e_<gen>_exp`: this would count the export twice.

In simulations, `f_e` is always zero and all export is direct: `v_e_<gen>_exp_direct` = `v_e_<gen>_exp`.

## 4. Export through the grid in an optimisation

After the optimisation, `f_e` is assigned to the generators in this order:

1. **Exits with their own tariff** (`tech_tariffs`): the export through the exit of a technology belongs to this technology. The rule is only needed to split it among the roof groups.
2. **General exit** (`f_e_default`): split among all generators with the chosen method, up to the generation that is still available.
3. **Rest**: goes to `f_e_other`.

Batteries cover local use before the generators do. Battery electricity therefore counts as exported only if the export exceeds the available generation of all generators.

## 5. Differences from earlier versions

Before this change, optimisation results had only the direct export in `v_e_<gen>_exp`. Electricity exported through the grid was included in `v_e_<gen>_cons`, i.e. it was reported as local use.

- To correct older files: `v_e_<gen>_exp` in an old file is `v_e_<gen>_exp_direct` in a new file. The export of a technology with its own tariff is in `f_e_<tech>`. The split of `f_e_default` is not in old files.
- Files with the column `f_e_other` have the new definition.
- `scenario_battery_plus_thermal_energy_storage` → `electricity_supply_order` was removed. `electricity_export_allocation` → `merit_order` replaces it; remove the old key from configuration files.
- Simulation results with the default settings are unchanged.

## 6. Limits

- The assignment is a convention, not a measurement. If the export per generator matters for a result, state the method.
- An `export_subsidy` is paid for direct export only, as in the optimisation. In simulations, all export is direct. If the generators have different subsidies, the choice of method and order therefore changes the subsidy revenue.
- National generation cannot be exported and does not take part.

## 7. Implementation

| File | Content |
|---|---|
| `dem_energy_balance.py` | `allocate_export` (the rule), `get_local_electricity_mix` (simulations), checks (1), (2) and (14) in `electricity_balance_test` |
| `dem_calliope.py` | `__allocate_grid_export` (optimisations) |
| `dem_helper.py` | `check_electricity_export_allocation` (input check) |
| `dem_constants.py` | `EXPORT_ALLOCATION_METHODS`, `EXPORT_GENERATORS`, `EXPORT_GENERATORS_OTHER` |
| `techs/` | `v_e_<gen>_exp_direct` of the generators, `f_e_other` of `grid_export` |
| `dem_output.py` | Electricity balance: export per generator and 'Other exported electricity' (`f_e_other`); Sankey export |

<!-- FOOTER: DEM – local use and export per generator -->
