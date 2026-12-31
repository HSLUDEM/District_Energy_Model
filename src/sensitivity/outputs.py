# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Outputs evaluated in a sensitivity study.

An output is one number per run. The config file of a study selects outputs by
name from CATALOGUE and can define further ones with:

    annual()         value of the annual results
    hourly_sum()     annual (or seasonal) sum of hourly results
    hourly_peak()    highest hourly value (sum of the columns in each hour)
    capacity()       capacity of a technology (capacities.csv of DEM)

Every run stores all hourly results, annual results, costs and capacities.
Outputs can therefore be added or changed after the runs; only the analysis has
to be repeated.
"""

import fnmatch
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
from pyarrow import feather

HOURLY_FILE = 'hourly_results.feather'
ANNUAL_FILE = 'annual_results.json'
COSTS_FILE = 'costs.json'
CAPACITIES_FILE = 'capacities.csv'
MODEL_INFO_FILE = 'model_info.json'
SPEC_FILE = 'run_spec.json'

# Winter half-year of the hydrological year (October to March). DEM simulates
# a calendar year of 8760 h starting on 1 January:
WINTER_MONTHS = (10, 11, 12, 1, 2, 3)
MONTH_OF_HOUR = pd.date_range('2050-01-01', periods=8760, freq='h').month.to_numpy()


class RunResults:
    """Results of one completed run (read from file when needed)."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self._cache = {}

    def _json(self, name):
        if name not in self._cache:
            self._cache[name] = json.loads((self.folder/name).read_text(encoding='utf-8'))
        return self._cache[name]

    @property
    def annual(self):
        return self._json(ANNUAL_FILE)

    @property
    def costs(self):
        return self._json(COSTS_FILE)

    @property
    def model_info(self):
        return self._json(MODEL_INFO_FILE)

    @property
    def config(self):
        return self._json(SPEC_FILE)['config']

    @property
    def capacities(self):
        if CAPACITIES_FILE not in self._cache:
            self._cache[CAPACITIES_FILE] = pd.read_csv(self.folder/CAPACITIES_FILE, index_col='tech')
        return self._cache[CAPACITIES_FILE]

    def hourly(self, columns):
        """
        Hourly sum of the given columns. Wildcards (*) are allowed; a column
        ending with '?' is optional (0 if it does not exist).
        """
        if 'columns' not in self._cache:
            self._cache['columns'] = feather.read_table(
                self.folder/HOURLY_FILE, memory_map=True).column_names
        selected = []
        for pattern in columns:
            found = fnmatch.filter(self._cache['columns'], pattern.rstrip('?'))
            if not found and not pattern.endswith('?'):
                raise KeyError(f"no column {pattern!r} in the hourly results")
            selected += found
        if not selected:
            return np.zeros(8760)
        return pd.read_feather(self.folder/HOURLY_FILE, columns=selected).to_numpy(dtype=float).sum(axis=1)


@dataclass(frozen=True)
class Output:
    name: str
    label: str
    unit: str
    compute: Callable # RunResults -> number

    @property
    def title(self):
        return f'{self.label} [{self.unit}]'


# =============================================================================
# Constructors
# =============================================================================

def annual(name, label, unit, key, scale=1.0):
    """Value <key> of the annual results (annual_results())."""
    return Output(name, label, unit, lambda run: float(run.annual[key])*scale)

def hourly_sum(name, label, unit, columns, months=None, scale=1.0):
    """Sum of hourly results over the year or over the given months (1-12)."""
    def compute(run):
        hourly = run.hourly(columns)
        if months is not None:
            hourly = hourly[np.isin(MONTH_OF_HOUR[:len(hourly)], months)]
        return float(hourly.sum())*scale
    return Output(name, label, unit, compute)

def hourly_peak(name, label, unit, columns, scale=1.0):
    """Highest hourly value of the sum of the columns (kWh per hour = kW)."""
    return Output(name, label, unit, lambda run: float(run.hourly(columns).max())*scale)

def capacity(name, label, unit, tech, column='total_kW', scale=1.0):
    """
    Capacity of a DEM technology. Columns: existing_kW, replacement_kW, new_kW,
    total_kW, storage_kWh. 0 if the technology is not part of the model.
    """
    def compute(run):
        if tech not in run.config:
            raise KeyError(f"unknown technology {tech!r}")
        if tech not in run.capacities.index:
            return 0.0
        number = float(run.capacities.loc[tech, column])
        if np.isnan(number):
            raise KeyError(f"{column} is not available for {tech!r} (see capacities.csv)")
        return number*scale
    return Output(name, label, unit, compute)


# =============================================================================
# Catalogue
# =============================================================================

def _dh_share(run):
    return 100.0*float(run.annual['v_h_dh_yr'])/float(run.annual['d_h_yr'])

# Export of rooftop PV: export at its own tariff(s) and direct export.
# Only available with grid_export -> tech_tariffs for rooftop PV; otherwise, the
# export of the technologies is not distinguished (use 'electricity_export'):
_PV_EXPORT = ['f_e_solar_pvrooftop*', 'v_e_pvrooftop_exp']

# Total grid import: cross-border import, Swiss supply mix (without national
# generation) and national generation (if modelled explicitly):
_IMPORT_TOTAL = ['m_e', 'v_e_nat?']

# Total export: via the grid connection (grid_export) and direct export of the
# technologies. v_e_pv_exp is left out, as it contains v_e_pvrooftop_exp:
_EXPORT_TOTAL = ['f_e', 'v_e_pvrooftop_exp', 'v_e_pvalpine_exp?', 'v_e_wp_exp?',
                 'v_e_hydro_exp?', 'v_e_bm_exp?']

CATALOGUE = {output.name: output for output in [
    Output('total_system_cost', 'Total system cost', 'CHF/a', lambda run: float(run.costs['monetary']['total'])),
    annual('co2_excl_mobility', 'CO₂ emissions excl. mobility fuels', 'kg/a', 'v_co2_excl_mobility_fuels_yr'),
    annual('co2_total', 'CO₂ emissions', 'kg/a', 'v_co2_tot_yr'),
    capacity('hp_capacity', 'Heat pump capacity', 'kW_th', 'heat_pump'),
    Output('dh_share', 'District heating share', '% of heat demand', _dh_share),
    capacity('dh_capacity', 'District heating capacity', 'kW_th', 'district_heating'),
    capacity('battery_capacity', 'Battery capacity', 'kWh', 'bes', 'storage_kWh'),
    capacity('tes_capacity', 'Decentralised TES capacity', 'kWh', 'tes_decentralised', 'storage_kWh'),
    Output('pv_rooftop_capacity', 'Rooftop PV capacity', 'kWp', lambda run: float(run.model_info['pv_rooftop_kWp'])),
    hourly_sum('import_cross_border', 'Electricity import, cross-border', 'kWh/a', ['m_e_cbimport']),
    hourly_sum('import_national', 'Electricity import, national generation', 'kWh/a', ['v_e_nat']),
    hourly_sum('import_total', 'Electricity import, total', 'kWh/a', _IMPORT_TOTAL),
    hourly_sum('pv_export', 'PV export', 'kWh/a', _PV_EXPORT),
    hourly_sum('electricity_export', 'Electricity export', 'kWh/a', _EXPORT_TOTAL),
    hourly_sum('national_unused', 'Unused national generation', 'kWh/a', ['v_e_nat_curt']),
    hourly_sum('import_cross_border_winter', 'Winter import (Oct–Mar), cross-border', 'kWh', ['m_e_cbimport'], WINTER_MONTHS),
    hourly_sum('import_total_winter', 'Winter import (Oct–Mar), total', 'kWh', _IMPORT_TOTAL, WINTER_MONTHS),
    hourly_peak('import_cross_border_peak', 'Peak import, cross-border', 'kW', ['m_e_cbimport']),
    hourly_peak('import_total_peak', 'Peak import, total', 'kW', _IMPORT_TOTAL),
    ]}


def select_outputs(selection):
    """
    Outputs of a study.

    Parameters
    ----------
    selection : list
        Names of outputs in CATALOGUE or own outputs (see constructors above).

    Returns
    -------
    dict
        {name: Output}
    """
    outputs = {}
    for item in selection:
        if isinstance(item, str):
            if item not in CATALOGUE:
                raise ValueError(f"OUTPUTS: unknown output {item!r}. Available: {', '.join(CATALOGUE)}.")
            item = CATALOGUE[item]
        if not isinstance(item, Output):
            raise ValueError(f"OUTPUTS: {item!r} is neither a name nor an output.")
        if item.name in outputs:
            raise ValueError(f"OUTPUTS: {item.name!r} is listed twice.")
        outputs[item.name] = item
    if not outputs:
        raise ValueError("OUTPUTS is empty.")
    return outputs

def evaluate(outputs, folder):
    """
    Evaluate the outputs of a completed run.

    Returns
    -------
    dict
        {output name: value}
    """
    run = RunResults(folder)
    values = {}
    for name, output in outputs.items():
        try:
            values[name] = output.compute(run)
        except (KeyError, FileNotFoundError) as error:
            raise ValueError(
                f"Output {name!r} is not available in {folder}: {error}. Remove it from "
                "OUTPUTS or adapt the DEM configuration.") from error
    return values
