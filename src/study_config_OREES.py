# -*- coding: utf-8 -*-
"""
Created on Thu Dec  3 2026

@author: UeliSchilt
"""

"""
Input of the DEM/OREES study (national-scale OREES results allocated to the
municipalities).

All study-specific input is defined in this file. It is used by:
    run_dem_local_OREES.py           single municipality (test run)
    run_dem_local_parallel_OREES.py  several municipalities in parallel
"""

import copy
from pathlib import Path

# =============================================================================
# General
# =============================================================================

# Simulated year ('current', 2035 or 2050):
YEAR = 2035

# Root directory containing the 'data' folder of the study (independent of
# the directory the scripts are started from):
ROOT_DIR = str(Path(__file__).resolve().parent.parent / 'OREES_study_root_dir')

# Suffix of the year-specific master, meta and simulation profiles files
# (see dem_paths.DEMPaths); default: ''
MASTER_DATA_SUFFIX = '_gwr2024_munic2026'

# Feed-in tariff of rooftop PV by plant size class (grid_export ->
# tech_tariffs, see below): hourly files created with DEM_pre_processing
# (pre_dem_pv_feed_in_tariffs.py) from the quarterly BFE reference market
# price of PV of this year, at least the minimum remuneration of the class
# (< 30 kW: 6.00 Rp./kWh; 30 to < 150 kW: 3.289 Rp./kWh, from the roof data of all
# 2,114 municipalities; >= 150 kW: none).
# Same for all simulated years. See doc/pv_rooftop_feed_in_tariffs.pdf.
PV_FEED_IN_TARIFF_YEAR = 2025

# =============================================================================
# Year-dependent input
# =============================================================================

if YEAR == 'current':
    objective_co2 = 0.12 # [CHF/kgCO2]
    year_type = 'current'
    future_year = None
    electrification_rate_percent = 0.0 # [%] see 'mobility' below
    tariff_factor = 1.0
    export_tariff_CHFpkWh = 0.00 # [CHF/kWh] default feed-in tariff (all export without own tariff, e.g. batteries, wind); rooftop PV: see PV_FEED_IN_TARIFF_YEAR
    pv_base_capex_small = 2928 # [CHF/kWp]
    pv_base_capex_medium = 1635 # [CHF/kWp]
    pv_base_capex_large = 1167 # [CHF/kWp]
    pv_export_tariff_CHFpkWh = 0.07 # [CHF/kWh] flat rooftop PV feed-in tariff; only used if the flat-tariff entry in grid_export -> tech_tariffs is switched on
    hp_capex = 3100 # [CHF/kWth]
    hp_capex_one_to_one_replacement = 2422 # [CHF/kWth]
    solarthermal_base_capex = 2020 # [CHF/kW_th]
    bes_capex = 400 # [CHF/kWh_el] Source: cosi report (converted from CHF/kW, assuming 4h-battery)
    bes_maintenance_cost = 0.7275 # [CHF/kWh/year] Source: cosi report (converted from CHF/kW/yr, assuming 4h-battery)
elif YEAR == 2035:
    objective_co2 = 0.2 # [CHF/kgCO2]
    year_type = 'future'
    future_year = 2035
    electrification_rate_percent = 45.0 # [%] see 'mobility' below
    tariff_factor = 1.10
    export_tariff_CHFpkWh = 0.00
    pv_base_capex_small = 2209 # [CHF/kWp]
    pv_base_capex_medium = 1197 # [CHF/kWp]
    pv_base_capex_large = 834 # [CHF/kWp]
    pv_export_tariff_CHFpkWh = 0.07 # [CHF/kWh] flat rooftop PV feed-in tariff; only used if the flat-tariff entry in grid_export -> tech_tariffs is switched on
    hp_capex = 2772 # [CHF/kWth]
    hp_capex_one_to_one_replacement = 2165 # [CHF/kWth]
    solarthermal_base_capex = 1687 # [CHF/kW_th]
    bes_capex = 211 # [CHF/kWh_el] Source: cosi report (converted from CHF/kW, assuming 4h-battery)
    bes_maintenance_cost = 0.385 # [CHF/kWh/year] Source: cosi report (converted from CHF/kW/yr, assuming 4h-battery)
elif YEAR == 2050:
    objective_co2 = 0.5 # [CHF/kgCO2]
    year_type = 'future'
    future_year = 2050
    electrification_rate_percent = 100.0 # [%] see 'mobility' below
    tariff_factor = 1.20
    export_tariff_CHFpkWh = 0.0
    pv_base_capex_small = 1768 # [CHF/kWp]
    pv_base_capex_medium = 821 # [CHF/kWp]
    pv_base_capex_large = 735 # [CHF/kWp]
    pv_export_tariff_CHFpkWh = 0.07 # [CHF/kWh] flat rooftop PV feed-in tariff; only used if the flat-tariff entry in grid_export -> tech_tariffs is switched on
    hp_capex = 2564 # [CHF/kWth]
    hp_capex_one_to_one_replacement = 2003 # [CHF/kWth]
    solarthermal_base_capex = 1509 # [CHF/kW_th]
    bes_capex = 157.5 # [CHF/kWh_el] Source: cosi report (converted from CHF/kW, assuming 4h-battery)
    bes_maintenance_cost = 0.3 # [CHF/kWh/year] Source: cosi report (converted from CHF/kW/yr, assuming 4h-battery)
else:
    raise ValueError(f"Year {YEAR} not implemented yet. Please implement the year-dependent input data for the DEM model.")

# =============================================================================
# Passenger cars (mobility)
# =============================================================================
# Electrification rate = share of passenger-car vehicle-km driven electrically.
# Plug-in hybrids (PHEV) are not considered: electric vehicle-km are BEV only,
# so the EV charging demand is electrification_rate_percent of the 100 % EV
# reference profile (as with the former demand_side.ev_integration_factor).
# The remaining vehicle-km are petrol and diesel cars; their fuel CO2 is
# included in v_co2_tot (see v_co2_excl_mobility_fuels_yr).

# Vehicle-km shares of today's mix (default mobility.baseline_shares_percent
# in inputs.py: BFS 2026) without PHEV, normalised to 100 %. Used for the base
# case and for the petrol/diesel ratio of the non-electric vehicle-km:
_shares_today_excl_phev = {'petrol': 66.30, 'diesel': 24.07, 'bev': 6.42}
_sum = sum(_shares_today_excl_phev.values())
MOBILITY_BASELINE_SHARES_PERCENT = {
    **{drive: 100.0*share/_sum for drive, share in _shares_today_excl_phev.items()},
    'phev_petrol': 0.0,
    'phev_diesel': 0.0,
    }

# =============================================================================
# Model input (deviating from the default input in input_files/inputs.py)
# =============================================================================
# 'district_number' is set by the run scripts (see below).

CONFIG_DICT = {
    'simulation':{
        'number_of_days': 365, #365, # [1-365] number of days to simulate (1 year = 365 days)
        'generate_plots': False,
        'save_results': True,
        },
    'optimisation':{
        'enabled': True,
        'objective_monetary':1.0,
        'objective_co2':objective_co2,
        },
    'scenarios':{
        'demand_side': True,
        'traffic_electrification': True, # requires mobility.enabled
        },
    'mobility':{ # passenger cars (see 'Passenger cars' above); also included in the base case
        'enabled': True,
        'ev_flexibility': True, # only in combination with optimisation
        'baseline_shares_percent': MOBILITY_BASELINE_SHARES_PERCENT, # base case; non-BEV part sets the scenario's petrol/diesel ratio
        'scenario_bev_share_percent': electrification_rate_percent, # [%] BEV share of vehicle-km in the scenario
        },
    'demand_side':{ # only applies if ['scenarios]['demand_side'] == True
        'simulation_year':{
            'type':year_type, # Options: 'current', 'future'
            'future_year': future_year, # Only relevant if type == future; Options: '2030', '2035', '2040', '2050'
            },
        'renovation_scenario' : 'renovation_low',
        'constant_total_renovation_rate': 0.018,
        },
    'heat_pump':{ #hp
        'capex': hp_capex, # [CHF/kWth]
        'capex_one_to_one_replacement': hp_capex_one_to_one_replacement, # [CHF/kWth]
        },
    'solarthermal_rooftop':{ # solar
        'base_capex': solarthermal_base_capex, # [CHF/kW_th]
        },
    'grid_supply':{
        'tariff_mode': 'munic_file',
        'tariff_factor': tariff_factor,
        'co2_intensity_mode': 'file',
        'co2_intensity_timeseries_filepath': 'data/electricity/co2_intensity_cross_border_import.feather', # [kgCO2/kWh] marginal CO2 intensity of cross-border import from OREES run 08-11 (relative to root_dir); see DEM_pre_processing/doc/DEM_OREES_co2_intensity_import.pdf
        },
    'national_generation':{ # nat (national generators allocated to the municipality, e.g. from a national model)
        'deployment':True,
        'data_dir': 'data/national_generation/', # directory with one profile file per generator; '' = <root_dir>/data/national_generation/; relative paths are relative to root_dir
        'generators':{
            'hydro_storage':{ # storage and pumped storage (OREES turbines)
                'file': 'hydro_storage.feather',
                'cost_CHFpkWh': 'grid_tariff',
                'co2_intensity': 0.0,
                'local_counterparts': ['hydro_power'],
                },
            'run_of_river':{ # existing run-of-river plants (OREES)
                'file': 'run_of_river.feather',
                'cost_CHFpkWh': 'grid_tariff',
                'co2_intensity': 0.0,
                'local_counterparts': ['hydro_power'],
                },
            'alpine_pv':{
                'file': 'alpine_pv.feather',
                'cost_CHFpkWh': 'grid_tariff',
                'co2_intensity': 0.0,
                'local_counterparts': ['solar_pvalpine'],
            },
            'wind':{ # new (OREES) + existing wind
                'file': 'wind.feather',
                'cost_CHFpkWh': 'grid_tariff',
                'co2_intensity': 0.0,
                'local_counterparts': ['wind_power'],
            },
            'waste':{ # existing waste incineration plants (OREES)
                'file': 'waste.feather',
                'cost_CHFpkWh': 'grid_tariff',
                'co2_intensity': 0.0, # [kgCO2/kWh] zero marginal emission factor for must-run waste-to-energy generation
                'local_counterparts': [],
            },
            'nuclear':{
                'file': 'nuclear.feather',
                'cost_CHFpkWh': 'grid_tariff',
                'co2_intensity': 0.0,
                'local_counterparts': [],
            },
            'gas':{
                'file': 'gas.feather',
                'cost_CHFpkWh': 'grid_tariff',
                'co2_intensity': 0.348, # [kgCO2/kWh] value for CCGT as calculated in DEM_OREES_co2_intensity_import_method_section.pdf; alternative, for OCGT: 0.564 from https://www.elcom.admin.ch/dam/de/sd-web/MvAi5LVJp1n5/konzeptspitzenlastgaskraftwerk.pdf pg. 22 and 89
                'local_counterparts': [],
            },
        },
    },
    'grid_export':{
        'tariff_mode': 'const', # 'const' or 'file'
        'tariff_timeseries_filepath': '',
        'co2_intensity_timeseries_filepath': '',
        'constant_tariff_CHFpkWh': export_tariff_CHFpkWh,
        'tech_tariffs':{
            # Own feed-in tariff of single technologies (optimisation only;
            # empty by default: all export at the default tariff). The export
            # at the own tariff is limited to the technology's generation in
            # each hour. See doc/grid_export_tech_tariffs.md. Technologies:
            # solar_pvrooftop, solar_pvalpine, wind_power, hydro_power,
            # anaerobic_digestion_chp, wood_gasification_chp, chp_gt,
            # gas_turbine_cp, steam_turbine, waste_to_energy; rooftop PV
            # by plant size class: solar_pvrooftop_small / _medium / _large
            # (roof groups with small / medium / large roof faces; existing
            # PV: small). Paths relative to ROOT_DIR.
            # To switch back to the flat tariff for all rooftop PV
            # (pv_export_tariff_CHFpkWh), comment out the three size-class
            # entries below and uncomment this one (both cannot be set):
            # 'solar_pvrooftop':{
            #     'tariff_mode':'const',
            #     'constant_tariff_CHFpkWh':pv_export_tariff_CHFpkWh, # [CHF/kWh]
            #     },
            'solar_pvrooftop_small':{ # < 30 kW
                'tariff_mode':'file',
                'tariff_timeseries_filepath':f'data/electricity/pv_feed_in_tariff_{PV_FEED_IN_TARIFF_YEAR}_lt30kW.feather',
                },
            'solar_pvrooftop_medium':{ # 30 to < 150 kW
                'tariff_mode':'file',
                'tariff_timeseries_filepath':f'data/electricity/pv_feed_in_tariff_{PV_FEED_IN_TARIFF_YEAR}_30to150kW.feather',
                },
            'solar_pvrooftop_large':{ # >= 150 kW
                'tariff_mode':'file',
                'tariff_timeseries_filepath':f'data/electricity/pv_feed_in_tariff_{PV_FEED_IN_TARIFF_YEAR}_ge150kW.feather',
                },
            },
        },

    'solar_pvrooftop':{
        # 'eta_overall': 0.23*0.95, # defined in inputs.py
        'lifetime':25,
        # 'base_capex':base_capex, # [CHF/kWp]
        'base_capex':[
            pv_base_capex_small,
            pv_base_capex_medium,
            pv_base_capex_large,
            pv_base_capex_small,
            pv_base_capex_medium,
            pv_base_capex_large,
            pv_base_capex_small,
            pv_base_capex_medium,
            pv_base_capex_large
            ],
        },

    'solar_pvalpine':{
        'deployment':False,
        },

    'wind_power':{ # wp
        'deployment':False,
        },

    'hydro_power':{ # hydro
        'deployment':False, # hydro power from OREES only (national generators hydro_storage and run_of_river)
        },

    'bes':{ # bes (battery energy storage)
        'eta_chg_dchg':0.95,
        'bes_gamma':0.0,
        'capacity_kWh_max':'inf',
        'chg_dchg_per_cap_max':0.25, # 4h-battery
        'lifetime':10,
        'capex':bes_capex, # [CHF/kWh_el] #TBC
        'maintenance_cost': bes_maintenance_cost, # [CHF/kWh_el/year]
        },

    # Biomass:
    # -------
    'hydrothermal_gasification':{ # hg
        'deployment':True,
        },
    'anaerobic_digestion_upgrade':{ # agu
        'deployment':True,
        },
    'anaerobic_digestion_upgrade_hydrogen':{ # aguh
        'deployment':True,
        },
    'anaerobic_digestion_chp':{ # aguc
        'deployment':True,
        },
    'wood_gasification_upgrade':{ # wgu
        'deployment':True,
        },
    'wood_gasification_upgrade_hydrogen':{ # wguh
        'deployment':True,
        },
    'wood_gasification_chp':{ # wguc
        'deployment':True,
        },
    'hydrogen_production':{ # hydp
        'deployment':True,
        },

    }

# =============================================================================
# Single run (run_dem_local_OREES.py)
# =============================================================================

SINGLE_RUN_OUTPUT_DIR = 'results/dem_output' # relative to ROOT_DIR

# Deviations from CONFIG_DICT for the single run (e.g. a short test run):
SINGLE_RUN_CONFIG_UPDATE = {
    'simulation':{
        'district_number': 351, # 2762,
        'number_of_days': 3,
        'generate_plots': True,
        },
    }

# =============================================================================
# Parallel run (run_dem_local_parallel_OREES.py)
# =============================================================================
# CONFIG_DICT is used as is; 'district_number' and 'solver_option_Threads'
# are set by the script. The number of parallel runs and solver threads
# (machine-specific) are set in the script.

# Results directory (relative to ROOT_DIR); one per year, so that results of
# different years are not mixed:
PARALLEL_RESULTS_DIR_NAME = f'results/parallel_runs_{YEAR}'

# .yaml file with the municipalities (BFS numbers) to be simulated (relative
# paths are relative to the directory of this file):
PARALLEL_BFS_LIST_FILE = '../config/district_numbers_parallel.yaml'
# PARALLEL_BFS_LIST_FILE = '../config/district_numbers_parallel_TEST.yaml'

# =============================================================================


def _deep_update(base, update):
    """Return a copy of the nested dict base, updated with the nested dict update."""
    result = copy.deepcopy(base)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_update(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result

def single_run_config_dict():
    """Model input of the single run: CONFIG_DICT updated with SINGLE_RUN_CONFIG_UPDATE."""
    return _deep_update(CONFIG_DICT, SINGLE_RUN_CONFIG_UPDATE)
