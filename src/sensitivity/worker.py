# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
One DEM run of a sensitivity study in its own process (started by runner.py):

    python -m sensitivity.worker <attempt folder>/run_spec.json

Reads the complete input from run_spec.json, runs DEM, checks the result and
writes to the attempt folder:
    hourly_results.feather   all hourly results of DEM
    annual_results.json      all annual results of DEM
    costs.json               cost module results
    capacities.csv           optimised capacities
    model_info.json          solver status, objective, rooftop PV in kWp, ...
    status.json              status 'succeeded' or 'failed'; written last
"""

import json
import os
import re
import signal
import sys
import threading
import time
import traceback
from pathlib import Path

from sensitivity.outputs import (
    ANNUAL_FILE, CAPACITIES_FILE, COSTS_FILE, HOURLY_FILE, MODEL_INFO_FILE)
from sensitivity.parameters import IMPORT_CO2_INTENSITY, SPACE_HEATING_DEMAND

STATUS_FILE = 'status.json'
UNMET_COLUMNS = ['d_e_unmet', 'd_h_unmet', 'd_h_unmet_dhn']

# Space heating columns of the building data (before and after renovation) and
# of the municipality data (total and allocation to the heating systems).
# Domestic hot water (DHW_demand_estimation_kWh, v_hw_*) is not changed.
SH_TOTAL = 'space_heating_demand_estimation_kWh'
SH_RENOVATED = 'heat_energy_demand_renov_estimate_kWh'
SH_BY_SYSTEM = ['v_h_' + s for s in ('eh', 'hp', 'dh', 'gb', 'ob', 'wb', 'solar', 'other')]

PV_TECH = re.compile(r'solar_pvrooftop_installation_(\d+)_(?:un)?occupied')


def plain(item):
    """Convert numpy objects etc. to types that can be written to JSON."""
    if isinstance(item, dict):
        return {str(k): plain(v) for k, v in item.items()}
    if isinstance(item, (list, tuple)):
        return [plain(v) for v in item]
    if hasattr(item, 'tolist'):
        return plain(item.tolist())
    if item is None or isinstance(item, (str, int, float, bool)):
        return item
    return str(item)

def write_json(path, item):
    """Write to a temporary file first, so that no incomplete file is left behind."""
    path = Path(path)
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(plain(item), f, indent=1, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def scale_space_heating(loaded, bfs, scale):
    """
    Scale the space heating demand of the data returned by
    dem_helper.get_com_files(): (name, canton, df_meta, df_com_yr).
    """
    name, canton, df_meta, df_com = loaded
    df_meta, df_com = df_meta.copy(deep=True), df_com.copy(deep=True)
    row = df_meta['GGDENR'] == bfs
    if row.sum() != 1:
        raise ValueError(f"Municipality {bfs}: exactly one row expected in the meta data.")
    # Future demand is a mixture of renovated and not renovated buildings:
    for column in (SH_TOTAL, SH_RENOVATED):
        df_com[column] = df_com[column]*scale
    for column in [SH_TOTAL] + SH_BY_SYSTEM:
        df_meta[column] = df_meta[column].astype(float)
        df_meta.loc[row, column] *= scale
    return name, canton, df_meta, df_com

def scale_import_co2_intensity(config, root_dir, folder, scale):
    """Write a scaled copy of the hourly CO2 intensity and use it in config."""
    import numpy as np
    import pandas as pd
    path = Path(root_dir)/config['grid_supply']['co2_intensity_timeseries_filepath'] # absolute paths are kept
    if path.suffix == '.npy':
        intensity = np.load(path)
    else:
        intensity = pd.read_feather(path).to_numpy()[:, 0]
    scaled = folder/'co2_intensity_import.feather'
    pd.DataFrame({'co2_intensity_kgCO2_per_kWh': intensity.astype(float)*scale}).to_feather(scaled)
    config['grid_supply']['co2_intensity_timeseries_filepath'] = str(scaled)

def pv_rooftop_kwp(model, energy_cap):
    """
    Installed rooftop PV capacity [kWp]. The capacity in the optimisation (and
    in capacities.csv) is the peak of the generation profile of each roof
    group; it is converted to kWp as in the cost calculation of DEM.
    """
    tech = model.tech_instances.get('solar_pvrooftop')
    kwp = 0.0
    for name, kw in energy_cap.items():
        match = PV_TECH.fullmatch(name)
        if match:
            kwp += kw*float(tech._capex_scaling[int(match.group(1))])
    return kwp


def run_dem(spec, folder):
    """Run DEM, save the results and return the status record."""
    from district_energy_model import dem_helper
    from district_energy_model.model import launch

    config, special, bfs = spec['config'], spec['special'], spec['bfs']
    if IMPORT_CO2_INTENSITY in special:
        scale_import_co2_intensity(config, spec['root_dir'], folder, special[IMPORT_CO2_INTENSITY])
    if special.get(SPACE_HEATING_DEMAND, 1.0) != 1.0:
        get_com_files = dem_helper.get_com_files
        def get_scaled_com_files(*args, **kwargs):
            return scale_space_heating(get_com_files(*args, **kwargs), bfs, special[SPACE_HEATING_DEMAND])
        dem_helper.get_com_files = get_scaled_com_files

    model = launch(
        root_dir=spec['root_dir'],
        config_files=False,
        config_dict=config,
        output_dir=str(folder/'dem_output'),
        hist_data_year=spec['hist_data_year'],
        current_year=spec['current_year'],
        master_data_suffix=spec['master_data_suffix'],
        )

    # Save all results before they are checked:
    results = model.model.results
    scaling = config['optimisation']['calliope_energy_scaling_factor']
    energy_cap = (results['energy_cap'].to_series()*scaling).groupby(lambda i: i.split('::', 1)[1]).sum()
    termination = str(results.attrs.get('termination_condition', 'unknown'))
    hourly = model.hourly_results().reset_index(drop=True)
    unmet = float(hourly[UNMET_COLUMNS].abs().sum().sum())
    hourly.to_feather(folder/HOURLY_FILE, compression='zstd')
    write_json(folder/ANNUAL_FILE, model.annual_results())
    write_json(folder/COSTS_FILE, model.total_cost())
    model.df_capacities.to_csv(folder/CAPACITIES_FILE, index=False)
    write_json(folder/MODEL_INFO_FILE, {
        'municipality': model.com_name_,
        'termination_condition': termination,
        'objective': results.attrs.get('objective_function_value'),
        'unmet_demand_kWh': unmet,
        'pv_rooftop_kWp': pv_rooftop_kwp(model, energy_cap),
        'calliope_energy_cap_kW': energy_cap.to_dict(),
        'dem_code': str(Path(dem_helper.__file__).parent),
        })

    n_hours = 24*config['simulation']['number_of_days']
    if len(hourly) != n_hours:
        raise ValueError(f"{len(hourly)} hourly results instead of {n_hours}.")
    if termination != 'optimal':
        raise ValueError(f"No optimal solution (termination condition: {termination}).")
    if not unmet <= spec['max_unmet_demand_kWh']: # also if NaN
        raise ValueError(f"Unmet demand of {unmet:.6g} kWh.")
    return {'status': 'succeeded', 'termination_condition': termination, 'unmet_demand_kWh': unmet}


def _stop_with_parent(parent):
    """Stop this run (incl. the solver process) if the runner no longer exists."""
    while os.getppid() == parent:
        time.sleep(5)
    os.killpg(os.getpgid(0), signal.SIGKILL)

def main(spec_file):
    folder = Path(spec_file).resolve().parent
    spec = json.loads(Path(spec_file).read_text(encoding='utf-8'))
    if os.name != 'nt' and os.getpgid(0) == os.getpid(): # started by the runner in its own process group
        threading.Thread(target=_stop_with_parent, args=(os.getppid(),), daemon=True).start()
    try:
        record = run_dem(spec, folder)
    except BaseException as error: # incl. SystemExit
        traceback.print_exc()
        record = {'status': 'failed', 'error': f'{type(error).__name__}: {error}'}
    write_json(folder/STATUS_FILE, record)
    return 0 if record['status'] == 'succeeded' else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
