# Feed-in tariffs of rooftop PV by plant size

*DEM and DEM pre-processing, 21 December 2026. Part A describes the method; Part B describes the implementation in the code.*

<!-- FOOTER: Feed-in tariffs of rooftop PV by plant size -->
<!-- PDF_TITLE: Feed-in tariffs of rooftop PV by plant size -->

# Part A: Method

## A1. Purpose

Until now, DEM paid one feed-in tariff for all exported rooftop PV electricity: either the default tariff of `grid_export` or one constant tariff for `solar_pvrooftop`. In Switzerland, the remuneration depends on the quarter of the year and, through the minimum remuneration, on the size of the plant.

The method below gives DEM an **hourly feed-in tariff for each of three plant size classes** (< 30 kW, 30 to < 150 kW, ≥ 150 kW). It is based on the quarterly reference market prices of PV for 2025 and the minimum remuneration in force since 1 January 2026.

## A2. Remuneration of PV electricity in Switzerland

**Purchase and remuneration obligation (Art. 15 EnG).** The network operator must take over renewable electricity fed into its grid and pay for it. If operator and producer do not agree on a price, the nationally harmonised price applies.

- **2026:** the harmonised price is the **quarterly reference market price** of the technology (Art. 15 EnFV).
- **From 1 January 2027:** the harmonised price is the **quarter-hourly market price** (day-ahead price for Switzerland). Existing plants without a smart meter keep the quarterly reference market price until a smart meter is installed, at the latest until 31 December 2027.

**Reference market price of PV (Art. 15 EnFV).** The BFE computes it as the mean of the Swiss day-ahead prices, weighted with the actual quarter-hourly feed-in of the load-profile-metered PV plants:

```
RMP(q) = Σ_t p(t) · E(t) / Σ_t E(t)      (t: quarter hours of quarter q)

p(t): day-ahead price of EPEX Spot, market area Switzerland, in CHF/MWh
E(t): net feed-in of the metered PV plants (Pronovo load profiles)
```

Prices exclude VAT. The BFE publishes them by the 10th working day after the end of the quarter.

**Minimum remuneration (Art. 15 Abs. 1bis EnG, Art. 12a EnV).** For plants below 150 kW, the Federal Council sets a minimum remuneration. If the reference market price is below it, the producer gets the difference. The paid tariff in a quarter is therefore:

```
tariff(q, class) = max( RMP(q), M(class) )
```

| Plant size (module power) | Minimum M [Rp./kWh] |
|---|---|
| < 30 kW, with or without self-consumption | 6.00 |
| 30 to < 150 kW, with self-consumption | 6.00 for the first 30 kW, 0.00 for the power above, i.e. **180 / P** (6.0 at 30 kW to 1.2 at 150 kW) |
| 30 to < 150 kW, without self-consumption | 6.20 |
| ≥ 150 kW | none |

- **Guarantees of origin (HKN)** are paid on top by some operators, but there is no obligation. They are not included.
- **Political status:** the Federal Council proposed abolishing the minimum remuneration (October 2026); the Council of States voted to keep it (December 2026). The decision of the National Council is open.

## A3. Data and assumptions

**Reference market prices 2025.** BFE, "Referenz-Marktpreise gemäss Art. 15 EnFV – Q3.2023 – Q4.2025" (9 March 2026), table for photovoltaics, quarterly prices:

| | Q1 | Q2 | Q3 | Q4 |
|---|---|---|---|---|
| CHF/MWh | 103.80 | 27.59 | 57.31 | 95.08 |
| Rp./kWh | 10.380 | 2.759 | 5.731 | 9.508 |

**Combination of years.** The minimum remuneration did not exist in 2025. The tariff therefore combines the 2025 prices with the 2026 rules. It is a constructed tariff for scenarios, not the tariff that was paid in 2025.

**Self-consumption.** DEM rooftop PV supplies the buildings of the district first. For the class 30 to < 150 kW, the rule **with self-consumption** (180 / P) is used.

**Size classes in DEM.** The DEM roof data group roof faces into 3 irradiation classes × 3 roof-face sizes (small, medium, large; groups 1–9) and one group for faces with existing PV (group 0). These roof-face sizes stand for the plant size classes:

| DEM roof-face size | Plant size class | Tariff key in DEM |
|---|---|---|
| small (groups 1, 4, 7) and existing PV (group 0) | < 30 kW | `solar_pvrooftop_small` |
| medium (groups 2, 5, 8) | 30 to < 150 kW | `solar_pvrooftop_medium` |
| large (groups 3, 6, 9) | ≥ 150 kW | `solar_pvrooftop_large` |

Existing PV gets the tariff of the class < 30 kW: most existing rooftop plants are small. The median useful area of the existing-PV faces per building is 89 m², about 16 kWp.

## A4. Minimum of the class 30 to < 150 kW

The rule 180 / P depends on the plant size P, but DEM uses one tariff for the whole class. The class gets the **mean of 180 / P over its buildings, weighted with their PV potential**:

```
M(30–150) = Σ_b E_b · 180 / P_b  /  Σ_b E_b      over all buildings b with 30 ≤ P_b < 150 kW

P_b = 0.18 kWp/m² · A_b     (A_b: useful roof area of the building, groups 1–9)
E_b = annual PV potential of the building (groups 1–9)
```

- **One building is one plant.** All its roof faces without existing PV are counted together.
- **Module power per area.** 0.18 kWp/m² corresponds to the efficiency of 18 % at 1 kW/m² used in DEM for the roof potential.
- **Data.** The DEM roof data of 13 municipalities (230, 261, 351, 448, 1002, 1061, 2613, 2762, 3203, 5929, 6056, 6076, 6753): 85,248 buildings with PV potential, of which 26,707 have 30 to < 150 kW. Their potential-weighted mean size is 66.3 kW (median 43.8 kW).

**Result: M(30–150) = 3.34 Rp./kWh.** The value depends on the municipalities in the roof data; with other roof data it is recomputed.

## A5. Resulting tariffs

Tariff [Rp./kWh, excl. VAT, without HKN]; **bold** where the minimum applies:

| Plant size class | Q1 | Q2 | Q3 | Q4 | Mean of the hours |
|---|---|---|---|---|---|
| < 30 kW | 10.380 | **6.000** | **6.000** | 9.508 | 7.964 |
| 30 to < 150 kW | 10.380 | **3.340** | 5.731 | 9.508 | 7.233 |
| ≥ 150 kW | 10.380 | 2.759 | 5.731 | 9.508 | 7.088 |

**Hourly series.** Each class gets 8760 hourly values. Hour h has the tariff of the quarter of its day in a year of 365 days:

| Quarter | Days | Hours (index from 0) |
|---|---|---|
| Q1 | 90 | 0–2159 |
| Q2 | 91 | 2160–4343 |
| Q3 | 92 | 4344–6551 |
| Q4 | 92 | 6552–8759 |

DEM time series follow the standard year, which starts a few days after 1 January. The quarter limits are not shifted for this; the error is 2–3 days at each limit.

## A6. How well the roof-face sizes stand for the plant sizes

The roof-face size classes describe single roof faces, while the tariff classes describe whole plants. The limits of the roof-face sizes are not documented in the code. In the roof data, the smallest per-building areas of the medium and large groups are 50.5 m² and 276.6 m², which suggests limits of about 50 m² and 275 m² useful area per face (about 9 kWp and 50 kWp).

To check the assignment, each building was put into a plant size class by its total area (one building = one plant, as in A4). The table shows where the PV potential of each roof-face size lies:

| Roof-face size | < 30 kW | 30 to < 150 kW | ≥ 150 kW |
|---|---|---|---|
| small | **53 %** | 35 % | 12 % |
| medium | 20 % | **57 %** | 24 % |
| large | 0 % | 21 % | **79 %** |
| all | 27 % | 42 % | 31 % |

For each roof-face size, the matching plant class holds the largest share of the potential. The assignment is an approximation: 47 %, 43 % and 21 % of the potential lie in other classes.

## A7. Use in the optimisation

Each size class exports through its own exit at the grid connection. In every hour, the export through an exit is limited to the electricity that the PV of this class delivers to the system (generation minus direct export). All other export (e.g. batteries) is paid at the default tariff of `grid_export`. The method of these exits is described in `grid_export_tech_tariffs.pdf`.

- The tariff is applied in **optimisations only**. Simulations do not remunerate exported electricity (existing limitation of DEM).
- Runs of less than a year start on 1 January, so they cover only the first quarters.

## A8. Limitations

- 2025 prices with 2026 rules (A3); the future of the minimum remuneration is politically open (A2).
- From 2027, the harmonised price is quarter-hourly; the quarterly tariff stands for plants without a smart meter and for a smoothed price.
- One representative minimum for the class 30 to < 150 kW (A4), from 13 municipalities.
- Roof-face sizes stand for plant sizes (A6).
- HKN are not included.

# Part B: Implementation

## B1. Overview

| Repository | Branch | Files |
|---|---|---|
| DEM_pre_processing | `feature/pv-feed-in-tariffs` | `src/pre_dem_pv_feed_in_tariffs.py` (new), `src/paths.py`, `data_raw/BFE_PV_Einspeiseverguetung/` (source PDFs) |
| District_Energy_Model | `feature/pv-rooftop-size-feed-in-tariffs` (from `origin/main` 3abf342) | `dem_solar_preprocessing_switzerland.py`, `techs/dem_tech_grid_export.py`, `dem_calliope.py`, `input_files/inputs.py`, `CHANGELOG.md`, `doc/grid_export_tech_tariffs.md`, this document |

The changes are not committed.

## B2. Pre-processing: `pre_dem_pv_feed_in_tariffs.py`

**User input** (top of the script):

| Constant | Meaning |
|---|---|
| `YEAR` | Year of the reference market prices (2025) |
| `REFERENCE_PRICES_PV` | Quarterly prices per year [CHF/MWh], typed in from the BFE PDF (no machine-readable source for the quarterly values in the repository) |
| `MIN_LT30_RP`, `MIN_30TO150_FIRST_KW`, `MIN_30TO150_FIRST_RP`, `MIN_30TO150_ABOVE_RP`, `MIN_GE150_RP` | Minimum remuneration (A2) |
| `P_LIMIT_SMALL`, `P_LIMIT_LARGE` | Size class limits, 30 and 150 kW |
| `DEM_REPO_DIR`, `ROOF_DATA_DIR` | DEM roof data for the representative minimum |
| `COPY_TO_DEM_DIRS` | DEM data directories that receive the output (`data/electricity`, `OREES_study_root_dir/data/electricity`) |

**Steps** (`main()`):

1. `read_buildings()` reads all `*_building_pv_dach.feather` files. Per building: module power `P_kW` (sum of `per_group_combined_grouping_group_<g>_areasum` of groups 1–9 × 0.18), potential `E` and the potential per roof-face size `E_small`, `E_medium`, `E_large` (from `..._energysum`).
2. `get_minimums()` returns the minimum per class; for 30 to < 150 kW the weighted mean of `minimum_30to150_rp(P)` (A4).
3. `get_summary()` returns the tariff per class and quarter: `max(price / 10, minimum)` in Rp./kWh, and in CHF/kWh.
4. `get_quarter_of_hours()` gives the quarter of each of the 8760 hours (90, 91, 92, 92 days).
5. One feather file per class is written and copied to `COPY_TO_DEM_DIRS`; then the summary and the report.

**Output** (`data_generated/pv_feed_in_tariffs/`):

| File | Content |
|---|---|
| `pv_feed_in_tariff_2025_lt30kW.feather` | One column `tariff_CHFpkWh`, 8760 rows |
| `pv_feed_in_tariff_2025_30to150kW.feather` | As above |
| `pv_feed_in_tariff_2025_ge150kW.feather` | As above |
| `pv_feed_in_tariff_2025_summary.csv` | Price, minimum, tariff and `minimum_applied` per class and quarter |
| `pv_feed_in_tariff_2025_report.txt` | Inputs, representative minimum, tariff table, table of A6 |

**Run** (from `src/`, environment with pandas and pyarrow):

```
python pre_dem_pv_feed_in_tariffs.py
```

**Other year.** Add the quarterly prices to `REFERENCE_PRICES_PV` and set `YEAR`; the file names contain the year.

## B3. DEM: inputs

Three new keys in `grid_export` → `tech_tariffs` (optimisation only), with the same entries as the other technologies (`tariff_mode`, `constant_tariff_CHFpkWh`, `tariff_timeseries_filepath`):

```
'grid_export':{
    ...
    'tech_tariffs':{
        'solar_pvrooftop_small':{    # < 30 kW (and existing PV)
            'tariff_mode':'file',
            'tariff_timeseries_filepath':'data/electricity/pv_feed_in_tariff_2025_lt30kW.feather',
            },
        'solar_pvrooftop_medium':{   # 30 to < 150 kW
            'tariff_mode':'file',
            'tariff_timeseries_filepath':'data/electricity/pv_feed_in_tariff_2025_30to150kW.feather',
            },
        'solar_pvrooftop_large':{    # >= 150 kW
            'tariff_mode':'file',
            'tariff_timeseries_filepath':'data/electricity/pv_feed_in_tariff_2025_ge150kW.feather',
            },
        },
    },
```

- The keys replace `solar_pvrooftop`: setting both stops the run with an error, because the export of the same generation would be limited twice.
- Each key can be used alone; the PV of the classes without a key exports at the default tariff.
- A relative `tariff_timeseries_filepath` of `tech_tariffs` is relative to `root_dir` (new; before: the working directory). The file must contain at least 8760 values, otherwise the run stops with an error. The default tariff of `grid_export` is unchanged.
- The configuration of the OREES study (`study_config_OREES.py`, branch `study/national-scale-orees`) is not changed; it still uses one constant tariff for `solar_pvrooftop`.

## B4. DEM: code changes

**`dem_solar_preprocessing_switzerland.py`.** The roof groups are defined here, so the size of a group is defined here as well:

- `ROOF_SIZES = ('small', 'medium', 'large')` and `EXISTING_PV_ROOF_SIZE = 'small'`.
- `get_roof_group_size(group)`: `ROOF_SIZES[(group - 1) % 3]` for groups 1–9, `EXISTING_PV_ROOF_SIZE` for group 0, error otherwise.

**`techs/dem_tech_grid_export.py`.**

- `TECH_TARIFF_TECHS` contains the three new keys.
- `TECH_TARIFF_PARTS` maps each new key to its DEM technology (`solar_pvrooftop`); `get_tech_tariff_dem_tech(key)` returns it (the key itself for all other keys).
- `check_tech_tariffs()` raises an error if a DEM technology and one of its parts are both set.
- `GridExport._load_tech_tariff()` loads the tariff of a key: relative paths are joined with `paths.root_dir`; missing files and files with fewer than 8760 values raise an error.

**`dem_calliope.py`.**

- `GRID_EXPORT_TECH_MATCH`: the new keys map to `('solar_pvrooftop_installation_', <size>)`.
- `matches_grid_export_tech()`: for such a tuple, a Calliope tech belongs to the key if its name is `solar_pvrooftop_installation_<group>_occupied` or `_unoccupied` and `get_roof_group_size(group)` is the size.
- The deployment check of `tech_tariffs` uses `get_tech_tariff_dem_tech()`: a key is used if `solar_pvrooftop` is deployed.

Everything else is unchanged and works per key as for the other technologies. Each key gets the exit `grid_export_<key>` at `Grid_Connection_Node`, with the key's tariff as negative `om_con`. The constraint `grid_export_<key>_limit_constraint` (`dem_calliope_cc.grid_export_tech_constraints`) applies in every timestep:

```
F_k(t) ≤ Σ_(i in k) P_i(t) − Σ_(i in k) X_i(t)

F_k: export through the exit of key k
P_i: generation (carrier_prod) of the PV installations i of the roof groups of k
X_i: their direct export (carrier_export)
```

The result columns are `f_e_solar_pvrooftop_small`, `_medium` and `_large`, plus `f_e_default` (`f_e` remains the total). The warnings before and after the optimisation (tariff at or above the import tariff, below the default tariff, export at own tariff while importing) apply per key.

## B5. Tests

**Unit checks.**

- Group size mapping: groups 0, 1, 4, 7 → small; 2, 5, 8 → medium; 3, 6, 9 → large.
- Name matching: alpine PV and other techs do not match.
- Error for `solar_pvrooftop` together with `solar_pvrooftop_small`.
- Relative file path resolved against `root_dir`.
- Errors for a missing file and for a file with 100 values.

**Optimisations.** Allschwil (2762), 7 days (1–7 January, i.e. Q1), default inputs, default feed-in tariff 0.06 CHF/kWh. All runs passed the cost consistency test (optimiser total = cost module).

| Case | tech_tariffs | Objective [CHF] | Export through the exits [kWh] |
|---|---|---|---|
| main | none (origin/main) | 1,000,591.37 | default 20,238.6 |
| base | none | 1,000,591.37 | default 20,238.6 |
| one_pv | `solar_pvrooftop` 0.08 | 1,000,279.15 | PV 15,611.1; default 4,627.5 |
| three_same | small, medium, large 0.08 | 1,000,279.15 | 2,046.3 / 5,200.7 / 8,364.0; default 4,627.5 |
| three_diff | 0.12 / 0.09 / 0.07 | 999,936.11 | 6,769.7 / 8,033.2 / 808.2; default 4,627.5 |
| files | 2025 tariff files | 999,907.60 | 924.6 / 6,322.4 / 8,364.0; default 4,627.5 |
| medium_only | medium 0.09 | 1,000,221.59 | medium 12,326.1; default 7,912.5 |

- **No new keys:** results identical to `origin/main` (objective and all hourly results).
- **Three classes with the same tariff:** same objective as one tariff for `solar_pvrooftop`.
- **Export limit:** in every case, the export of each class is at most the PV it delivers, in every hour (largest excess 2·10⁻¹² kWh).
- **Revenue of the files case:** 15,611.1 × 0.1038 + 4,627.5 × 0.06 = 1,898.07 CHF, equal to the revenue of the grid export in the results (1,898.08 CHF).
- **Hourly flows:** they are the same as in the base case in all runs (differences below 10⁻¹¹ kWh). In this short January case, the tariffs only change which exit pays for the export. With equal tariffs (three_same, files in Q1), the split between the classes is arbitrary.

**Not tested.** Runs that reach Q2–Q4 (more than 90 days) did not fit into the memory of the test machine (7 GB). The quarterly values are checked in the files (hours 2159/2160, 4343/4344, 6551/6552).
