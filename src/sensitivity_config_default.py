# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Template for a sensitivity study (used by run_sensitivity.py).

Example: competition of heat pumps, decentralised thermal energy storage (TES)
and rooftop PV in 2050 for three municipalities. For an own study, copy this
file, change the settings and choose another STUDY_DIR.

    python run_sensitivity.py morris --config sensitivity_config_default.py --dry-run

Further settings and their default values: SETTINGS in sensitivity/config.py.
"""

from sensitivity.parameters import SPACE_HEATING_DEMAND, factor, value

# =============================================================================
# Study
# =============================================================================

ROOT_DIR = '..' # directory containing the 'data' folder (relative to this file)
STUDY_DIR = 'results/sensitivity_heating_2050' # relative to ROOT_DIR

MUNICIPALITIES = { # name: BFS number
    'Luzern': 1061,
    'Breitenbach': 2613,
    'Suchy': 5929,
    }

# Year for which the demand is simulated: 'current', 2030, 2035, 2040 or 2050
# (demand_side.simulation_year). Costs and prices are not adapted automatically:
YEAR = 2050

HIST_DATA_YEAR = 2016 # year of the weather and demand data
CURRENT_YEAR = 2026   # year of the municipality mapping and default year of tariffs

# =============================================================================
# DEM input (deviating from the default input in input_files/inputs.py)
# =============================================================================
# Alternatively or additionally, YAML config files can be used (applied before
# CONFIG_DICT): CONFIG_FILES_DIR = '../config/config_files'

CONFIG_DICT = {
    'simulation':{
        'number_of_days': 365,
        },
    'optimisation':{
        'enabled': True,
        'objective_monetary': 1.0,
        'objective_co2': 0.0, # [CHF/kgCO2] CO2 price; part of the objective, but not of the reported cost
        },
    'scenarios':{
        'demand_side': YEAR != 'current',
        },
    'demand_side':{
        'simulation_year':{
            'type': 'current' if YEAR == 'current' else 'future',
            'future_year': None if YEAR == 'current' else YEAR,
            },
        },
    'heat_pump':{
        'capex': 3018, # [CHF/kW_th]
        'capex_one_to_one_replacement': 2422, # [CHF/kW_th]
        'cop_mode': 'location_based',
        },
    'district_heating':{
        'demand_share_type': 'fixed_current', # today's share of district heating
        },
    'tes_decentralised':{
        'deployment': True,
        'capex': 64, # [CHF/kWh_th]
        'capacity_kWh_max': 'inf',
        'eta_chg_dchg': 0.95,
        'tes_gamma': 0.001, # [1/h]
        'chg_dchg_per_cap_max': 0.1,
        'optimized_initial_charge': True,
        'connections':{'heat_pump': True, 'solar_thermal': False},
        },
    'solar_pvrooftop':{
        'base_capex': 2079, # [CHF/kWp]
        },
    'grid_supply':{
        'tariff_mode': 'const',
        'constant_tariff_CHFpkWh': 0.29,
        },
    'grid_export':{
        'tariff_mode': 'const',
        'constant_tariff_CHFpkWh': 0.06,
        },
    'tes':{'deployment': False},
    'tes_sites':{'deployment': False},
    'bes':{'deployment': False},
    'solar_pvalpine':{'deployment': False},
    'wind_power':{'kWp_max': 0.0}, # no new wind power (would be built for export only)
    }

# Additional runs at the reference values with another DEM input:
REFERENCE_VARIANTS = {
    'no_tes': {'tes_decentralised': {'deployment': False}},
    }

# =============================================================================
# Parameters
# =============================================================================
# factor(<input>, ..., low=, high=): multiplies the value(s) in the DEM input.
# value(<input>, ..., low=, high=):  replaces the value(s) in the DEM input.
# <input>: position in the DEM input; wildcards * (within one level) and ** (any
# number of levels). All inputs of a parameter are changed together. Default
# reference: 1 for factor() and the value in the DEM input for value().

PARAMETERS = {
    'import_tariff': value('grid_supply.constant_tariff_CHFpkWh', low=0.145, high=0.580, label='Import tariff', unit='CHF/kWh'),
    'export_tariff': value('grid_export.constant_tariff_CHFpkWh', low=0.03, high=0.12, label='Export tariff', unit='CHF/kWh'),
    'hp_quality_factor': factor('heat_pump.quality_factor_*', low=0.8, high=1.2, label='Heat pump quality factor'),
    'gas_price': value('**.gas_price_CHFpkWh', low=0.065, high=0.260, label='Natural gas price', unit='CHF/kWh'),
    'oil_price': value('**.oil_price_CHFpl', low=0.50, high=2.00, label='Heating oil price', unit='CHF/l'),
    'co2_price': value('optimisation.objective_co2', low=0.0, high=0.2, label='CO₂ price', unit='CHF/kg'),
    'hp_capex': factor('heat_pump.capex', 'heat_pump.capex_one_to_one_replacement', low=0.5, high=1.5, label='Heat pump investment cost'),
    'tes_capex': factor('tes_decentralised.capex', low=0.5, high=1.5, label='TES investment cost'),
    'pv_capex': factor('solar_pvrooftop.base_capex', low=0.5, high=1.5, label='PV investment cost'),
    'space_heating_demand': factor(SPACE_HEATING_DEMAND, low=0.8, high=1.2, label='Space heating demand'),
    'interest_rate': value('**.interest_rate', low=0.01, high=0.05, label='Interest rate', unit='-'),
    # Feed-in tariff of a single technology (requires an entry in grid_export -> tech_tariffs):
    # 'wind_feed_in_tariff': factor('grid_export.tech_tariffs.wind_power.tariff_factor', low=0.5, high=1.5, label='Wind feed-in tariff'),
    }

# =============================================================================
# Outputs
# =============================================================================
# Names from CATALOGUE in sensitivity/outputs.py or own outputs, e.g.
#     from sensitivity.outputs import annual, capacity, hourly_peak, hourly_sum
#     hourly_sum('hp_electricity', 'Electricity demand of heat pumps', 'kWh/a', ['u_e_hp'])
# Can be changed after the runs (then only repeat the analysis).

OUTPUTS = [
    'total_system_cost',
    'co2_total',
    'hp_capacity',
    'tes_capacity',
    'pv_rooftop_capacity',
    'import_total',
    ]

# =============================================================================
# Designs
# =============================================================================

# Morris screening: trajectories*(number of parameters + 1) + 1 run (reference)
# + variants per municipality
MORRIS = {
    'trajectories': 15,
    'levels': 4,       # even number
    'candidates': 100, # random trajectories, from which well-spread ones are selected
    'seed': 20260923,
    }

# Parameter sweeps (blocks 'fine', 'conditional' and 'grids' as chosen after the
# Morris screening). The design can be extended later; completed runs are kept:
SWEEPS = {
    'points': 7, # values per parameter over its range
    'points_per_parameter': {'gas_price': 3},
    'fine': ['import_tariff', 'hp_capex', 'tes_capex', 'pv_capex', 'oil_price', 'co2_price', 'export_tariff'],
    'fine_points': 13,
    'conditional': [ # (swept parameter, parameter held at its lowest and highest value)
        ('tes_capex', 'import_tariff'),
        ('hp_capex', 'import_tariff'),
        ('import_tariff', 'oil_price'),
        ('import_tariff', 'co2_price'),
        ('pv_capex', 'export_tariff'),
        ],
    'conditional_points': 7,
    'grids': [('import_tariff', 'hp_capex')],
    'grid_points': 6,
    }

# =============================================================================
# Execution
# =============================================================================

N_PARALLEL_RUNS = 10
THREADS_PER_RUN = 8
RAM_LIMIT_PERCENT = 85.0 # [%] of the physical RAM of the system; see sensitivity/runner.py
