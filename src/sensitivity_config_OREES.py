# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Sensitivity study for the DEM/OREES study (used by run_sensitivity.py).

The DEM input (year, technologies, costs, tariffs, national generation, ...)
is taken unchanged from study_config_OREES.py. It is the reference of the
sensitivity study. This file only defines what is varied and evaluated.

    python run_sensitivity.py morris --config sensitivity_config_OREES.py --dry-run
"""

import study_config_OREES as orees

from sensitivity.parameters import IMPORT_CO2_INTENSITY, factor, value

# =============================================================================
# Study
# =============================================================================

ROOT_DIR = orees.ROOT_DIR
STUDY_DIR = f'results/sensitivity_{orees.YEAR}' # relative to ROOT_DIR; one per year (YEAR in study_config_OREES.py)

MUNICIPALITIES = { # name: BFS number
    'Luzern': 1061,
    'Breitenbach': 2613,
    'Suchy': 5929,
    }

CONFIG_DICT = orees.CONFIG_DICT
MASTER_DATA_SUFFIX = orees.MASTER_DATA_SUFFIX

# =============================================================================
# Parameters
# =============================================================================
# factor(<input>, ..., low=, high=): multiplies the value(s) in the DEM input.
# value(<input>, ..., low=, high=):  replaces the value(s) in the DEM input.
# To leave out a parameter, comment it out.

PARAMETERS = {
    # Import tariff and cost of national generation (one parameter). National
    # generators with cost 'grid_tariff' follow the import tariff; if a
    # generator has its own cost, it is multiplied by the same factor:
    'import_tariff': factor(
        'grid_supply.tariff_factor',
        'national_generation.generators.*.cost_CHFpkWh',
        low=0.7, high=1.5, label='Import tariff incl. national generation'),
    # One factor for the feed-in tariffs of all plant size classes:
    'pv_feed_in_tariff': factor(
        'grid_export.tech_tariffs.solar_pvrooftop*.tariff_factor',
        low=0.5, high=1.5, label='PV feed-in tariff'),
    'gas_price': factor('**.gas_price_CHFpkWh', low=0.5, high=2.0, label='Natural gas price'),
    'oil_price': factor('**.oil_price_CHFpl', low=0.5, high=2.0, label='Heating oil price'),
    # PROPOSED RANGE, TO BE CONFIRMED: rounded range of the lower and upper
    # variant of the hourly CO2 intensity (annual mean 0.67 and 1.37 times the
    # base variant; co2_intensity_cross_border_import_L / _U.feather):
    'import_co2_intensity': factor(IMPORT_CO2_INTENSITY, low=0.65, high=1.4, label='CO₂ intensity of import'),
    # PROPOSED RANGE, TO BE CONFIRMED:
    'dh_co2_intensity': factor('district_heating.co2_intensity', low=0.5, high=1.5, label='CO₂ intensity of district heating'),
    'co2_price': value('optimisation.objective_co2', low=0.0, high=0.5, label='CO₂ price', unit='CHF/kg'),
    'hp_capex': factor(
        'heat_pump.capex', 'heat_pump.capex_one_to_one_replacement',
        low=0.5, high=1.5, label='Heat pump investment cost'),
    'battery_capex': factor('bes.capex', low=0.5, high=1.5, label='Battery investment cost'),
    'pv_capex': factor('solar_pvrooftop.base_capex', low=0.5, high=1.5, label='PV investment cost'),
    # PROPOSED RANGE, TO BE CONFIRMED:
    'dh_tariff': factor('district_heating.tariff_CHFpkWh', low=0.5, high=1.5, label='District heating tariff'),
    'interest_rate': value('**.interest_rate', low=0.01, high=0.05, label='Interest rate', unit='-'),
    }

# =============================================================================
# Outputs
# =============================================================================
# Names from CATALOGUE in sensitivity/outputs.py. Can be changed after the runs
# (then only repeat the analysis). Winter: October to March.

OUTPUTS = [
    'total_system_cost',
    'co2_excl_mobility',
    'hp_capacity',
    'dh_share',
    'dh_capacity',
    'battery_capacity',
    'pv_rooftop_capacity',
    'import_cross_border',
    'import_national',
    'pv_export',
    'national_unused',
    'import_cross_border_winter',
    'import_total_winter',  # cross-border + national generation
    'import_cross_border_peak',
    'import_total_peak',    # cross-border + national generation
    ]

# =============================================================================
# Designs
# =============================================================================

# Morris screening: trajectories*(number of parameters + 1) + 1 runs per municipality
MORRIS = {
    'trajectories': 15,
    'levels': 4,
    'candidates': 100,
    'seed': 20260923,
    }

# Parameter sweeps. 'fine', 'conditional' and 'grids' are to be chosen after the
# Morris screening; the study can then be continued with the additional runs:
SWEEPS = {
    'points': 7,
    'points_per_parameter': {}, # e.g. {'gas_price': 3}
    'fine': [],                 # e.g. ['import_tariff', 'pv_capex']
    'fine_points': 13,
    'conditional': [],          # e.g. [('battery_capex', 'import_tariff')]: battery_capex at low and high import_tariff
    'conditional_points': 7,
    'grids': [],                # e.g. [('import_tariff', 'pv_capex')]
    'grid_points': 6,
    }

# =============================================================================
# Execution
# =============================================================================
# One run needs about 15 to 20 min with 8 threads and up to 25 GB of RAM for a
# short time.

N_PARALLEL_RUNS = 10
THREADS_PER_RUN = 8
RAM_LIMIT_PERCENT = 85.0 # [%] of the physical RAM of the system; see sensitivity/runner.py
