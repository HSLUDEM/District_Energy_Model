# -*- coding: utf-8 -*-
"""
Created on Tue Feb 20 12:20:38 2024

@author: UeliSchilt
"""

#Relevant years:

# DATA_YEAR = 2025 # Year in which data was acquired, used e.g. for renovation rates
RENOVATION_YEAR = 2025 # Year in which data was acquired for renovation rates
CURRENT_YEAR = 2026
HIST_DATA_YEAR_DEFAULT = 2016
# METEO_YEAR = 2023 # Year used for meteorological data as "present"

# -----------------------------------------------------------------------------
# Universal fixed constants:

CONV_MJ_to_kWh = 1000/3600 # Conversion from [MJ] to [kWh]
CONV_kWh_to_MJ = 1/CONV_MJ_to_kWh

# -----------------------------------------------------------------------------
# Material properties:

DENSITY_oil_kgpl = 0.9 # Density of oil [kg/l]

# -----------------------------------------------------------------------------
# Heat demand calculation with heating degree days/hours:
T_base_new = 12.0 # Base temperature for new buildings [°C]
T_base_old = 15.0 # Base temperature for old buildings [°C]

# Old/new classification by building period (GWR code GBAUP): buildings with
# GBAUP <= GBAUP_OLD_MAX (built before 1981) are 'old' (T_base_old), the others
# 'new' (T_base_new). Buildings without a building period count as old, i.e. as
# if built before 1919 (oldest category 8011; conservative assumption).
GBAUP_OLD_MAX = 8015

# GWR building period classes (GBAUP): first construction year (GBAUJ) of each
# class. 8011: before 1919, 8012: 1919-1945, ..., 8023: 2016 and later
# (checked against the master data: no building with both GBAUJ and GBAUP
# outside these limits). Used to set GBAUP for buildings without it
# (dem_demand.fill_building_period); buildings without GBAUJ get GBAUP_OLDEST.
GBAUP_FIRST_YEAR = {
    8012: 1919, 8013: 1946, 8014: 1961, 8015: 1971, 8016: 1981, 8017: 1986,
    8018: 1991, 8019: 1996, 8020: 2001, 8021: 2006, 8022: 2011, 8023: 2016,
    }
GBAUP_OLDEST = 8011


# -----------------------------------------------------------------------------
# Grid import
# !!! TMP: MUST BE IMPLEMENTED DYNAMICALLY !!!

# Swiss electricity mix:
# Source: BFE, Schweizerische Elektrizitätsstatistik 2021 (Fig. 1)
#share_hydro = (26.4 + 35.1)*0.01 # 0.01 as conversion to percentage
#share_nuclear = 28.9*0.01
#share_conventional_chp = 1.9*0.01
#share_renewable_chp = 1.7*0.01
#share_renewable_other = 6.0*0.01

# =============================================================================
# 2022: NOT USED ANYMORE!!!
# SHARE_HYDRO = (24.4 + 28.4)*0.01 # 0.01 as conversion to percentage
# SHARE_NUCLEAR = 36.4*0.01
# SHARE_CONVENTIONAL_CHP = 1.4*0.01
# SHARE_RENEWABLE_CHP = 1.7*0.01
# SHARE_RENEWABLE_OTHER = 7.7*0.01

# SHARE_RENEWABLE_IMPORT = 0.2 # [-] share of renewable electricity of cross-border imported electricity
# =============================================================================

# -----------------------------------------------------------------------------
# District Heating:
    


# -----------------------------------------------------------------------------
# Timeframe for generating weather files from meteostat (dem_demand.meteostat_weather_data(...)):
# tf_meteostat_start = '2020-01-01 00:00'
# tf_meteostat_end = '2022-12-31 23:00'
# tf_meteostat_start = '2023-01-01 00:00'
# tf_meteostat_end = '2023-12-31 23:00'

# -----------------------------------------------------------------------------
# Munics to omit: (due to not really being munics)
munics_omit = [
    5391, # Comunanza Cadenazzo_Monteceneri
    2391, # Staatswald Galm
    ]


# -----------------------------------------------------------------------------
# Error metrics

# Accepted (acc) difference in energy balances:
DIFF_ACC = 0.1
DIFF_SUM_ACC = 1.0 # 5.0 # 1.0 # 0.15

# Accepted negative values:
NEG_ACC =  -0.1 # -100000000000 #
NEG_ACC_REL = 1e-6 # accepted negative values relative to the largest absolute value (solver accuracy)
NEG_ACC_REL_PROFILE = 1e-9 # accepted negative values of input demand components relative to their largest absolute value (rounding errors)

# Accepted share of unmet demand in optimisation (annual unmet demand / annual demand):
UNMET_SHARE_ACC = 1e-3

# Accepted relative difference between the optimiser's total costs (monetary, CO2)
# and the cost module (Kostenmodul) after an optimisation:
COST_CONSISTENCY_REL_ACC = 1e-6

# Accepted relative difference between the annual space heating demand of all
# buildings and the sum of the old and new building groups (compute_d_h_yr):
D_H_S_SPLIT_REL_ACC = 1e-6

# Accepted constraint violation (one timestep) by solver:
MAX_VIOLATION_kWh = 0.05 # 1e-6

# -----------------------------------------------------------------------------
# Split of the electricity export among the generators (electricity_export_allocation)

EXPORT_ALLOCATION_METHODS = ('merit_order', 'pro_rata')

# Generators with own result columns for local use (v_e_*_cons) and export
# (v_e_*_exp), in the default merit order:
EXPORT_GENERATORS = (
    'solar_pvrooftop',
    'solar_pvalpine',
    'wind_power',
    'biomass',
    'hydro_power',
    )

# Generators without these columns (they only generate in optimisations);
# their export is reported in f_e_other:
EXPORT_GENERATORS_OTHER = (
    'chp_gt',
    'gas_turbine_cp',
    'steam_turbine',
    'waste_to_energy',
    )

# -----------------------------------------------------------------------------
# Biomass technologies that co-produce heat (heat_biomass) in a fixed ratio:
BIOMASS_HEAT_TECHS = [
    'anaerobic_digestion_upgrade_hydrogen',
    'anaerobic_digestion_chp',
    'wood_gasification_upgrade',
    'wood_gasification_upgrade_hydrogen',
    'wood_gasification_chp',
    ]
