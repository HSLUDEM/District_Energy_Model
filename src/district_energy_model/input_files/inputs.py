# -*- coding: utf-8 -*-
"""
Created on Thu Mar 14 15:02:00 2024

@author: UeliSchilt
"""

import numpy as np

# -----------------------------------------------------------------------------
# Mobility: source observations for automatic year-dependent defaults.
# Source observations for the supported model years (retrieved 2026-12-04; 2024/2025 verified 2026-12-07).
#
# BFS: national passenger-car stock, reference date 30 September.
# https://statistik.admin.ch/de/asset/36410753
# https://disseminate.stats.swiss/rest/data/CH1.MFZ_IVS,DF_MFZ_1_TECH,1.0.0/_T._T._T.._T._T._T.A?startPeriod=2016&endPeriod=2025
# Columns: PC, PH, DC, DH, HP, HD, EL (conventional/HEV petrol,
# conventional/HEV diesel, petrol/diesel PHEV, BEV). Retain original counts;
# gas and other unsupported drives are excluded. Both PHEV groups are assigned
# to petrol by the DEM assumption. Historical FCEV are absorbed by normalising
# the modelled groups, as in the future proportional redistribution.
#
# 2026: provisional BFS percentages, including HEV in petrol/diesel.
# https://statistik.admin.ch/de/news/2026-0291
#
# Future: BFE (2023), Verstaendnis Ladeinfrastruktur 2050, original Excel
# appendix, sheet Er_Szenarien, rows 15-18 (stock, NOT registrations),
# columns 2030/2035/2040/2050. Published rounded millions of passenger cars.
# https://pubdb.bfe.admin.ch/de/publication/download/11384
# These are the original report's projections, not the later geo.admin dataset.
# No rebasing of the forecast, interpolation, efficiency or mileage growth is
# applied. Calculations and redistribution are implemented in dem_mobility.


BFS_STOCK_COUNTS = {
    # year: (PC, PH, DC, DH, HP, HD, EL)
    2016: (3146810, 49309, 1291488, 3410, 5640, 584, 9222),
    2017: (3124295, 56665, 1346954, 3543, 8445, 683, 12893),
    2018: (3118299, 64885, 1379696, 3884, 12199, 780, 17363),
    2019: (3106164, 78543, 1391346, 6349, 15658, 786, 26808),
    2020: (3085927, 101916, 1381426, 11016, 24926, 836, 41457),
    2021: (3052481, 145929, 1361830, 20858, 45309, 1363, 69775),
    2022: (2998551, 189867, 1324032, 30461, 64232, 1816, 108112),
    2023: (2955792, 241179, 1277347, 43031, 81450, 2162, 153673),
    2024: (2903253, 304959, 1223915, 55760, 100166, 2679, 200803),
    2025: (2838944, 381739, 1161746, 67459, 123636, 3094, 249832)
}

BFS_2026_PERCENT = {'petrol': 66.1, 'diesel': 24.0, 'bev': 6.4, 'phev_petrol': 3.2}

BFE_FUTURE_STOCK_MILLIONS = {
    # year: (ICE, PHEV, BEV, FCEV)
    2030: (3.03, 0.56, 1.11, 0.02),
    2035: (1.82, 0.66, 2.11, 0.06),
    2040: (0.96, 0.48, 3.08, 0.12),
    2050: (0.27, 0.10, 3.89, 0.23),
}

# Community:
com_nr = 2762 # Allschwil (Switzerland)

# -----------------------------------------------------------------------------
toggle_plot = True

toggle_save_results = True

toggle_energy_balance_tests = True # !ONLY SET TO FALSE FOR TESTING!


# -----------------------------------------------------------------------------
# Creating a pareto front:
toggle_load_pareto_results = False # overrides toggle_create_pareto... and loads results from file instead

# -----------------------------------------------------------------------------

pvpf = 50 # [%] pv potential factor (pvpf)
wppf = 50 # [%] wp potential factor (wppf) wind power
fhrp = 100 # [%] fossil heater replacement factor (fhrp)
ehrp = 100 # [%] electric heater replacement factor (ehrp)


tes_cap = 'inf' #12 # 0.20 # [GWh] TES capacity *1000'000 kWh; Forsthaus: 12-15GWh
tes_ic = 0.0 # [-] TES initial charge (fraction of total storage capacity)
tesdc_cap = 'inf' #10 # 0.20 # [GWh] TES (decentralised) capacity *1000'000 kWh;
# tesdc_cap = 10 # 0.20 # [GWh] TES (decentralised) capacity *1000'000 kWh;


tesdc_ic = 0.0 # [-] TES (decentralised) initial charge (fraction of total storage capacity)
bes_cap = 'inf' #0.20 # [GWh] BES capacity *1000'000 kWh
# bes_cap = 0.2 #0.20 # [GWh] BES capacity *1000'000 kWh

bes_ic = 0.0 # [-] TES initial charge (fraction of total storage capacity)
gtes_cap = 'inf' #1e6 # [GWh] BES capacity *1000'000 kWh
gtes_ic = 0.0 # [-] TES initial charge (fraction of total storage capacity)

ws_cap = 'inf' #1e6 # [GWh] WS capacity *1000'000 kWh
ws_ic = 0.0 # [-] WS initial charge (fraction of total storage capacity)

hes_cap = 'inf' #1e6 # [GWh] BES capacity *1000'000 kWh
hes_ic = 0.0 # [-] TES initial charge (fraction of total storage capacity)

tech_cap_default = 1e32 # [kW]

hv_oil = 42.9 # [MJ/kg] Heating value (lower) of oil
hv_gas = 46.0 # [MJ/kg] Heating value (lower) of gas
hv_wood = 15.0 # [MJ/kg] Heating value (lower) of wood
hv_msw = 12.0 # [MJ/kg] Heating value (lower) of municipal solid waste; https://vbsa.ch/artikel/aggregierte-zahlen-der-kehricht-verwertungs-anlagen-der-schweiz

# VAT convention: all costs, prices and tariffs exclude VAT.
# Known exception: oil_price is based on the Migrol price index, which includes
# VAT (not adjusted). The VAT basis of many other cost values has not been
# checked against their sources.
oil_price = 1.00 # 1.00 # [CHF/l] Oil price
gas_price = 0.13 #0.15 #0.13 # [CHF/kWh] price of natural gas # see: https://gaspreise.preisueberwacher.ch/web/index.asp
wood_price = 0.5 # [CHF/kg] price of wood
msw_price = -0.30 # [CHF/kg] price of municipal solid waste (msw); negative because it is a revenue.
dh_tariff = 0.13 # [CHF/kWh_th] district heating tariff
wh_tariff = 0.01 # [CHF/kWh_th]
whlt_tariff = 0.01 # [CHF/kWh_th]

grid_tariff_CHFpkWh = 0.29 # [CHF/kWh] electricity tariff; used in grid_supply tariff_mode 'const'
grid_feed_in_tariff_CHFpkWh = 0.06
interest_rate = 0.025

virtual_export_tariff_pv = 0.0
virtual_export_tariff_wind = 0#-0.0001
virtual_export_tariff_biomass = 0#-0.0002
virtual_export_tariff_hydro = 0#-0.0003

force_asynchronous_storage = True
no_force_asynchronous_storage_export_subsidy = 1e-5


# master_path = paths.simulation_data_dir + paths.master_file
# master_file = pd.read_feather(master_path)

# EGID_List = master_file.loc[:100000, 'EGID']
# EGID_List = []
# EGID_List = master_file.loc[:9000, 'EGID']
# EGID_List = []

# Scenario input:
# (consider creating input in YAML file)
scen_techs = {
    'meta_data':{
        'custom_district':{
            'implemented': False,
            # 'EGID_List': EGID_List,
            'EGID_List': [],
            'scaling_factors': {}, #scaling factors for demand columns, e.g. 'space_heating_demand_estimation_kWh': 1.5, to increase space heating demand by 50%,
            'custom_district_name':'Test_Scenario',
            'manual_district': False,  #Are manual data added to the district?
            'manual_district_df_com_path': '', #Location of the file with the dataframe for the manual district
            'manual_district_df_solar_rooftop_profiles_path': '', #Location of the file, in which the rooftop solar information for the manual district is stored (1)
            'manual_district_df_solar_rooftop_building_data_path': '', #Location of the file, in which the rooftop solar information for the manual district is stored (1)            
            }
        },
    'heat_pump':{ #hp
        'deployment':True,
        # 'deployment':False,
        'kW_th_max':'inf',
        'lifetime':25,
        'interest_rate':interest_rate,
        'capex': 3018, # [CHF/kWth] Source: Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi
        'capex_one_to_one_replacement': 2422, #[CHF/kWth] Source:Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'maintenance_cost': 32, # [CHF/kW/year] Source:Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'fixed_demand_share':False, # If set to 'True', a fixed share (per timestep) of the total heat demand will be served by this tech
        'fixed_demand_share_val':0.0, # [-] Only relevant if fixed_demand_share == True; the share(per timestep) of the total heat demand served by this tech; ensure that resource and max. cap are set accordingly
        'only_allow_existing':False, # Only relevant for optimisation; if set to 'True', only the existing (allready installed) capacity can be used; CAREFUL: Avoid conflict with fixed_demand_share.
        
        'cop_mode': "location_based", # "from_file", "constant", "location_based"
        'cop_timeseries_file_path': 'input_files/cop_timeseries_test.feather',
        'cop_constant_value': 5.5,
        'quality_factor_ashp_new' : 0.4,
        'quality_factor_ashp_old' : 0.4,
        'quality_factor_gshp_new' : 0.48,
        'quality_factor_gshp_old' : 0.48,
        },

    'electric_heater':{ # eh
        'deployment':True,
        # 'deployment':False,
        'kW_max':'inf',
        'lifetime':25,
        'interest_rate':interest_rate,
        'replacement_factor':ehrp/100,
        'capex':0.0, # No new electric heaters allowed
        'capex_one_to_one_replacement': 800, #[CHF/kWth] Hofmeister, M. and Guddat, M., Techno-economic projections until 2050 for smaller heating and cooling technologies in the residential and tertiary 
        'maintenance_cost': 0, # [CHF/kW/year]
        'fixed_demand_share':False, # If set to 'True', a fixed share (per timestep) of the total heat demand will be served by this tech
        'fixed_demand_share_val':0.0, # [-] Only relevant if fixed_demand_share == True; the share(per timestep) of the total heat demand served by this tech;
        },
              
    'oil_boiler':{ # ob
        'deployment':True,
        # 'deployment':False,
        'kW_th_max':'inf',
        'hv_oil_MJpkg':hv_oil, # 42.9, # [MJ/kg] Heating value (lower) of oil
        'eta':0.85,
        'oil_price_CHFpl':oil_price, # 1.00, # [CHF/l] Oil price; see: https://www.migrol.ch/de/energie-w%C3%A4rme/heiz%C3%B6lpreisentwicklung/preisindex/
        'lifetime':25,
        'interest_rate':interest_rate,
        'replacement_factor':fhrp/100,
        'capex':2041, # [CHF/kW] Source: Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi
        'capex_one_to_one_replacement': 1628, #[CHF/kWth]
        'maintenance_cost': 36, # [CHF/kW/year] Source:Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'fixed_demand_share':False, # If set to 'True', a fixed share (per timestep) of the total heat demand will be served by this tech
        'fixed_demand_share_val':0.0, # [-] Only relevant if fixed_demand_share == True; the share(per timestep) of the total heat demand served by this tech;
        'only_allow_existing':False, # Only relevant for optimisation; if set to 'True', only the existing (allready installed) capacity can be used; CAREFUL: Avoid conflict with fixed_demand_share.
        },
    
    'gas_boiler':{ # gb
        'deployment':True,
        # 'deployment':False,
        'kW_th_max':'inf',
        'hv_gas_MJpkg':hv_gas, # 46.0, # [MJ/kg] Heating value (lower) of gas
        'eta':0.90,
        'gas_price_CHFpkWh':gas_price, # [CHF/kWh] price of gas
        'lifetime':25,
        'interest_rate':interest_rate,
        'replacement_factor':fhrp/100,
        'capex':1592, # [CHF/kW_th] Source: Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi
        'capex_one_to_one_replacement': 1042, #[CHF/kWth]
        'maintenance_cost': 46, # [CHF/kW/year] Source: Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'fixed_demand_share':False, # If set to 'True', a fixed share (per timestep) of the total heat demand will be served by this tech
        'fixed_demand_share_val':0.0, # [-] Only relevant if fixed_demand_share == True; the share(per timestep) of the total heat demand served by this tech;
        'only_allow_existing':False, # Only relevant for optimisation; if set to 'True', only the existing (allready installed) capacity can be used; CAREFUL: Avoid conflict with fixed_demand_share.
        },
                              
    'wood_boiler':{ # wb
        'deployment':True,
        # 'deployment':False,
        'kW_th_max':'inf',
        'hv_wood_MJpkg':hv_wood, # [MJ/kg] Heating value (lower) of wood
        'eta':0.80,
        'wood_price_CHFpkg':wood_price, # [CHF/kg] price of wood
        'lifetime':25,
        'interest_rate':interest_rate,
        'replacement_factor':fhrp/100,
        'capex': 2254, # Source: Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi
        'capex_one_to_one_replacement': 2128, # [CHF/kWth] Source: Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'maintenance_cost': 41, # [CHF/kW/year] Source: Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'fixed_demand_share':False, # If set to 'True', a fixed share (per timestep) of the total heat demand will be served by this tech
        'fixed_demand_share_val':0.0, # [-] Only relevant if fixed_demand_share == True; the share(per timestep) of the total heat demand served by this tech;
        'only_allow_existing':False, # Only relevant for optimisation; if set to 'True', only the existing (allready installed) capacity can be used; CAREFUL: Avoid conflict with fixed_demand_share.
        },
                              
    'district_heating':{ # dh
        'deployment':True,
        # 'deployment':False, # 
        'demand_share_type':'free', # Constraint type in regard to what share of the demand will be supplied by district heating (in every timestep; optimisation only); options: 'fixed', 'min', 'max', 'free', 'fixed_current', 'min_current'
            # 'fixed_current' / 'min_current': like 'fixed' / 'min', but with the current share of the municipality instead of demand_share_val (which is then ignored):
            # heat demand (space heating + hot water) of the buildings connected to DH today (Heating_System 'v_h_dh'; renovated demand if total renovation is active)
            # divided by the annual heat demand used in the optimisation. This is the demand that sizes the existing network (grid category 0), so 'fixed_current'
            # fills today's network exactly (no grid expansion). Municipalities without DH get the share 0. Requires grid_kW_th_max >= capacity of the existing network.
        'demand_share_val':0.5, # [-] The value of the share of district heating; e.g. 0.5 for 50%; relevant for types 'fixed', 'min', or 'max'
        'import_kW_th_max':'inf', # Heat import capacity
        'grid_kW_th_max':'inf',
        'investment_dh_grid_per_m': 400, # [CHF / m]
        'maintenance_cost_dh_grid_per_m' : 5, # [CHF / m / year]
        'closeness_based_dh_expansio_cost' : True,
        'capex' : 1442, #[CHF/kW] relevant if and only if closeness_based_dh_expansio_cost==False # Source: Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi
        'maintenance_cost' : 15, # [CHF/kW/year] relevant if and only if closeness_based_dh_expansio_cost==False Source: Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'simulation_grid_category_fill': 'cheapest_first', # Only affects simulations (the optimiser chooses the grid categories itself):
            # order in which the district heating output is assigned to the grid categories for the grid costs
            # (capex of grid expansion, maintenance). The existing grid is always filled first. Options:
            # 'category_order': then the new categories in the order 1, 2, 3 (nearest buildings connect first; default if not given)
            # 'cheapest_first': then the new categories from the lowest to the highest annual cost per kW, as the optimiser does

        'tariff_CHFpkWh':dh_tariff, # 0.15, # Average from "Faktenblatt Thermische Netze"; only used for import
        'co2_intensity': 0.108,
        'lifetime':25,
        'interest_rate':interest_rate,
        # 'capex':10000 # NOT YET IMPLEMENTED
        'heat_sources':{ # only applies to optimisation scenario
            'import':True,
            'chp_gt':False, # if True, tech chp_gt must be deployed
            'steam_turbine':False, # if True, tech steam_turbine must be deployed
            'waste_to_energy':False, # if True, tech waste_to_energy must be deployed,
            'heat_pump_cp':False, # if True, tech heat_pump_cp must be deployed !!! TECH NOT YET IMPLEMENTED !!!
            'heat_pump_cp_lt':False, # 
            'oil_boiler_cp' :False,
            'electric_heater_cp' :False,
            'wood_boiler_cp' :False,
            'gas_boiler_cp' :False,
            'deep_geothermal': False, #deep geothermal well
            'waste_heat': False,
            'biomass': False
            },
        },
    
    'solar_pvrooftop':{ # pv
        'deployment':True,
        'kWp_max':'inf', 
        'eta_overall': 0.23*0.95,
        'lifetime':25,
        'base_capex':[2928,1635,1167,2928,1635,1167,2928,1635,1167], #capex per installed kWp power. This is not the same as the peak of the solar PV production; Source: Photovoltaikmarkt:Lionel Bloch, Planair SA Yannick Sauter, Planair SA Florent Jacqmin, Planair SA Preisbeobachtungsstudie 2024 https://pubdb.bfe.admin.ch/de/publication/download/12228capex per installed kWp power. This is not the same as the peak of the solar PV production. Source: Photovoltaikmarkt: Preisbeobachtungsstudie 2024 Lionel Bloch, Planair SA Yannick Sauter, Planair SA Florent Jacqmin, Planair SA Preisbeobachtungsstudie 2024 https://pubdb.bfe.admin.ch/de/publication/download/12227
        # base_capex: one number for all groups, or a list with one value per
        # group that has a cost, i.e. all groups except the existing group 0.
        # There are NUM_GROUPS = 10 roof groups (dem_solar_preprocessing_switzerland.py):
        # group 0 = existing installations; groups 1-9 = 3 irradiation classes
        # (1-3 low, 4-6 medium, 7-9 high) x 3 roof-face sizes (small, medium,
        # large). The list therefore has 9 values for groups 1-9, in the order
        # small/medium/large for low, then medium, then high irradiation.
        # [CHF/kWp installed]
        'base_maintenance_cost': [37.0]*10, # [CHF/kWp/year]
        # base_maintenance_cost: one number for all groups, or a list with one
        # value per group including the existing group 0, i.e. NUM_GROUPS = 10
        # values for groups 0-9 (same group order as above).
        # Groups missing in a municipality keep their position (zero potential).
        'interest_rate':interest_rate,
        'export_subsidy': 0 if force_asynchronous_storage else no_force_asynchronous_storage_export_subsidy,
        'only_use_installed':False,
        },

    'solar_pvalpine':{ # pv
        'deployment':True,
        'kWp_max':'inf', 
        'eta_overall': -1.0, #Not used by code.
        'lifetime':25,
        'base_capex':4370, #capex per installed kWp power. upper limit, Quelle: Harnessing solar power in the Alps: A study on the financial viability of mountain PV systems (RePEc:eee:appene:v:375:y:2024:i:c:s0306261924014028)This is not the same as the peak of the solar PV production.
        'base_maintenance_cost': 45.0, # [CHF/kWp/year] 
        'interest_rate':interest_rate,
        'export_subsidy': 0 if force_asynchronous_storage else no_force_asynchronous_storage_export_subsidy,
        'only_use_installed':False,
        },

        
    'solarthermal_rooftop':{ # solar
        'deployment':True, 
        'kW_th_max':'inf',
        'eta_overall':0.7,
        'lifetime':25,
        'interest_rate':interest_rate,
        'base_capex': 1950, # [CHF/kW_th] Source: Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'base_capex_one_to_one_replacement': 1000, #[CHF/kW_th] does nothing
        'base_maintenance_cost': 9, # [CHF/kW_th/year]
        'export_subsidy': 0 if force_asynchronous_storage else no_force_asynchronous_storage_export_subsidy,
        'only_use_installed': False
        },

    
    'wind_power':{ # wp
        'deployment':True,
        # 'deployment':False,
        'kWp_max': tech_cap_default,
        'kWp_max_systemwide': 'inf',
        'lifetime':25,
        'capex_CHFpkWp': 2190, # 1400, # Source: Bauer et al. (2017) “Potentials, costs and environmental assessment of electricity generation technologies.” PSI, WSL, ETHZ, EPFL. Paul Scherrer Institut, Villigen PSI, Switzerland. 
        'maintenance_cost': 11.3, # [CHF/kW/year]
        'interest_rate':interest_rate,
        'potential_integration_factor':wppf/100,
        'virtual_export_tariff':virtual_export_tariff_wind,
        'export_subsidy': 0 if force_asynchronous_storage else no_force_asynchronous_storage_export_subsidy,
        'wind_power_installed_allocation': 'local', # options: 'national', 'local'
        'v_e_wp_national_recalc':False # Set to True for recalculation of hourly national wind power profile of installed capacity; default should be False.
        # 'profile_type':'total' # options: 'annual', 'winter', 'total' !!! NOT USED !!!
        },
    
    'hydro_power':{ # hydro # Fokus auf "local" hydro_power !!! MUSS NOCH IN dem_tech.py IMPLEMENTIERT WERDEN!!!
        'deployment':True,
        # 'deployment':False,
        'kWp_max':'inf',
        'existing_decentralised':True, # NOCH NICHT IMPLEMENTIERT
        'lifetime':25,
        'capex':6735, # [CHF/kW] Source: Bauer et al. (2017) “Potentials, costs and environmental assessment of electricity generation technologies.” PSI, WSL, ETHZ, EPFL. Paul Scherrer Institut, Villigen PSI, Switzerland. 
        'maintenance_cost': 130, # [CHF/kW/year]
        'interest_rate':interest_rate,
        'virtual_export_tariff':virtual_export_tariff_hydro,
        'export_subsidy': 0 if force_asynchronous_storage else no_force_asynchronous_storage_export_subsidy,
        },
       
    'grid_supply':{ # grid
        'deployment':True,
        # 'deployment':False,
        'kW_max':'inf',
        'tariff_mode': 'munic_file', # 'munic_file': value of the municipality from a file; 'const': constant_tariff_CHFpkWh; 'timeseries': hourly values from tariff_timeseries_filepath
        'co2_intensity_mode': 'const', # 'const': constant_co2_intensity; 'file': hourly values from co2_intensity_timeseries_filepath
        'tariff_munic_filepath': '', # 'munic_file': rows: municipalities (GGDENR); columns: years; values: [CHF/kWh]; '' = <root_dir>/data/electricity/electricity_tariff_munic.feather
        'tariff_year': 'auto', # 'munic_file': year of the tariff; 'auto' = simulated year, or the last year of the file (with a warning) if the simulated year is not in the file
        'tariff_timeseries_filepath': '', # 'timeseries': feather (first column) or npy file with 8760 values [CHF/kWh]
        'co2_intensity_timeseries_filepath': '', # 'file': feather (first column) or npy file with 8760 values [kgCO2/kWh]; a relative path is relative to root_dir
        'constant_tariff_CHFpkWh':grid_tariff_CHFpkWh, #0.29, # 'const': [CHF/kWh] electricity tariff
        'tariff_factor':1.0, # [-] factor applied to the tariff in all modes (e.g. for future scenarios)
        'constant_co2_intensity':0.097, # [kgCO2/kWh] Source: Verband Schweizerischer Elektrizitätsunternehmen VSE CO2-Gehalt des Strommix Schweiz https://www.strom.ch/de/media/15408/download
        'lifetime':25,
        'interest_rate':interest_rate
        },

    'national_generation':{ # nat (national generators allocated to the municipality, e.g. from a national model)
        'deployment':False,
        'data_dir':'', # directory with one profile file per generator; '' = <root_dir>/data/national_generation/; relative paths are relative to root_dir
        'export_big_M_kWh':'auto', # [kWh] upper bound of hourly export used in the no-re-export constraint (optimisation); 'auto' or a number
        'import_big_M_kWh':'auto', # [kWh] upper bound of hourly grid import used in the national-before-import constraint (optimisation); 'auto' or a number; grid_supply kW_max is used if finite
        'generators':{
            # One entry per generator (empty by default), e.g.:
            # 'nuclear':{
            #     'file':'nuclear.feather', # rows: 8760 h; columns: municipality numbers (BFS); values: allocated generation [kWh]
            #     'cost_CHFpkWh':'grid_tariff', # [CHF/kWh] cost of used national generation: a number, or 'grid_tariff' for the tariff of grid_supply (default if omitted)
            #     'co2_intensity':0.0, # [kgCO2/kWh]
            #     'local_counterparts':[], # local techs contained in this profile (e.g. ['hydro_power']); must be switched off
            #     },
            },
        },

    'grid_export':{ # grid
        'deployment':True,
        'kW_max': None, # not used; the grid connection capacity is grid_supply kW_max (limits import and export)
        'tariff_mode': 'const', # 'const' or 'file'
        'co2_intensity_mode': 'const',
        'tariff_timeseries_filepath': '',
        'co2_intensity_timeseries_filepath': '',

        'constant_tariff_CHFpkWh':grid_feed_in_tariff_CHFpkWh, #0.29, # [CHF/kWh] electricity feed-in tariff (default tariff: all export without own tariff, e.g. batteries)
        'constant_co2_intensity':0.0, # [kgCO2/kWh] CO2 credit of exported electricity (all exports)
        'lifetime':25,
        'interest_rate':interest_rate,
        'tech_tariffs':{
            # Own feed-in tariff of single technologies (optimisation only;
            # empty by default: all export at the default tariff). The export
            # at the own tariff is limited to the technology's generation in
            # each hour. See doc/grid_export_tech_tariffs.md. Technologies:
            # solar_pvrooftop, solar_pvalpine, wind_power, hydro_power,
            # anaerobic_digestion_chp, wood_gasification_chp, chp_gt,
            # gas_turbine_cp, steam_turbine, waste_to_energy. E.g.:
            # 'solar_pvrooftop':{
            #     'tariff_mode':'const', # 'const' (default) or 'file'
            #     'constant_tariff_CHFpkWh':0.08, # [CHF/kWh]
            #     'tariff_timeseries_filepath':'', # .feather or .npy with 8760 values (tariff_mode 'file'); a relative path is relative to root_dir
            #     },
            # Rooftop PV by plant size class instead of one tariff for all
            # (roof groups with small / medium / large roof faces; existing
            # PV: small), e.g. with the 2025 quarterly tariffs from
            # DEM_pre_processing (pre_dem_pv_feed_in_tariffs.py; see
            # doc/pv_rooftop_feed_in_tariffs.pdf):
            # 'solar_pvrooftop_small':{ # < 30 kW
            #     'tariff_mode':'file',
            #     'tariff_timeseries_filepath':'data/electricity/pv_feed_in_tariff_2025_lt30kW.feather',
            #     },
            # 'solar_pvrooftop_medium':{ # 30 to < 150 kW
            #     'tariff_mode':'file',
            #     'tariff_timeseries_filepath':'data/electricity/pv_feed_in_tariff_2025_30to150kW.feather',
            #     },
            # 'solar_pvrooftop_large':{ # >= 150 kW
            #     'tariff_mode':'file',
            #     'tariff_timeseries_filepath':'data/electricity/pv_feed_in_tariff_2025_ge150kW.feather',
            #     },
            },
        },
              
    'tes':{ # tes (thermal energy storage) (large scale, connected to District Heating Network)
        'deployment':False,
        'force_asynchronous_prod_con': force_asynchronous_storage,
        # 'deployment':False,
        'eta_chg_dchg': 0.95, # 0.95 * 0.95 = 0.9025 round trip efficiency
        'tes_gamma': 0.00008, # [/h] 0.001,
        'capacity_kWh_max':tes_cap*1e6 if tes_cap != 'inf' else 'inf',
        'force_cap_max':False, # implement max. storage capacity (kWh)
        'chg_dchg_per_cap_max':0.01, # max. charge/discharge (kW) per storage cap (kWh) per timestep
        'initial_charge':tes_ic,
        'optimized_initial_charge': True, #optimize the intial=final sos. This disables initial_charge
        'connections':{
            # 'heat_pump':False, # connection to decentralised heat pumps; usually when dh is not connected
            'district_heating_network':True,
            'district_heat_import':True,
            'chp_gt':True,
            'steam_turbine':True,
            'waste_to_energy':True,
            'oil_boiler_cp':True,
            'electric_heater_cp':True,
            'wood_boiler_cp':True,
            'gas_boiler_cp':True,
            'heat_pump_cp':True, # heat pump central plant
            'heat_pump_cp_lt':True, # heat pump central plant
            'deep_geothermal': True, #deep geothermal well
            'waste_heat': False,
            'biomass': True
            },
        'lifetime':25,
        'capex':3.40, #[CHF/kWh_th] Pit; 19 for Tank Storage; 2.16 for Borehole TES; Lüchinger et al. (2025) Cost Analysis for Large Thermal Energy Storage Systems  DOI: 10.1115/1.4069122 
        'maintenance_cost': 0, # [CHF/kWh_th/year]
        'interest_rate':interest_rate
        },

    'tes_sites':{ # tes sites (thermal energy storage) (large scale, connected to District Heating Network): sites with different properties
        'deployment':False,
        'force_asynchronous_prod_con': force_asynchronous_storage,
        'list_generation_mode': 'stub', #options: 'stub', 'externally_controlled'
        'generation_function_parameters': {}, #if 'externally_controlled', pass here {'list_of_tes_options': [...]} the list of tes sites
        'interest_rate':interest_rate
        },

    'tes_decentralised':{ # tesdc
        'deployment':False,
        'force_asynchronous_prod_con': force_asynchronous_storage,
        # 'deployment':False,
        'eta_chg_dchg': 0.95, # 0.95 * 0.95 = 0.9025 round trip efficiency
        'tes_gamma':0.005, # (Begründung: https://pubdbtest.bfe.admin.ch/de/publication/download/7687 , 1000 Liter ergibt 0.0067, Absenkung wegen reale Speicher besser als Norm, Grössenverteilung
        'capacity_kWh_max':tesdc_cap*1e6 if tesdc_cap != 'inf' else 'inf',
        'chg_dchg_per_cap_max':0.1, # max. charge/discharge (kW) per storage cap (kWh) per timestep
        'initial_charge':tesdc_ic,
        'optimized_initial_charge': True, #optimize the intial=final sos. This disables initial_charge
        'connections':{
            'heat_pump':True, # connection to decentralised heat pumps; usually when dh is not connected
            'solar_thermal':False, # CONNECTION NOT YET IMPLEMENTED
            },
        'lifetime':25,
        'capex': 64, # Water tank # [CHF/kWh_th] Danish Energy Agency / European Commission Joint Research Centre, Techno-economic projections until 2050 for smaller heating and cooling technologies in the residential and tertiary sector in the EU, 2017 # 59, #1.67, # [CHF/kWh_th] J. Košičan et al., A Multicriteria Methodology to Select the Best Installation of Solar Thermal Power in a Family House, Energies 13 (2020), 1047.
        'maintenance_cost': 0.02, # [CHF/kWh_th/year]
        'interest_rate':interest_rate
        },
            
    'bes':{ # bes (battery energy storage)
        'deployment':True,
        'force_asynchronous_prod_con': force_asynchronous_storage,
        # 'deployment':False,
        'eta_chg_dchg':0.95, # 0.95 * 0.95 = 0.9025 round trip efficiency
        'bes_gamma':7e-5, # 95% nach einem Monat, Wikipedia: LFP
        'capacity_kWh_max':bes_cap*1e6 if bes_cap != 'inf' else 'inf',
        'chg_dchg_per_cap_max':1.0, # max. charge/discharge (kW) per storage cap (kWh) per timestep
        'initial_charge':bes_ic,
        'optimized_initial_charge': True, #optimize the intial=final sos. This disables initial_charge
        'lifetime':10,
        'interest_rate':interest_rate,
        'capex':586, # [CHF/kWh_el] (15 kWh capacity) Source: sws_batteriemonitor Maja Schoch
        'maintenance_cost': 2.0, # [CHF/kWh_el/year]
        },
    
    'gtes':{ # gtes (gas tank energy storage) (large tank with gas)
        'deployment':False,
        'force_asynchronous_prod_con': force_asynchronous_storage,
        # 'deployment':False,
        'eta_chg_dchg':0.95, # 0.95 * 0.95 = 0.9025 round trip efficiency
        'gtes_gamma':0.0,
        'capacity_kWh_max':gtes_cap*1e6 if gtes_cap != 'inf' else 'inf',
        'chg_dchg_per_cap_max':0.1, # max. charge/discharge (kW) per storage cap (kWh) per timestep
        'initial_charge':gtes_ic,
        'optimized_initial_charge': True, #optimize the intial=final sos. This disables initial_charge
        'lifetime':25,
        'interest_rate':interest_rate,
        'capex':9.5, # [CHF/kWh] Gerad M. Freeman, Jay Apt, Seth Blumsack, Thomas Coleman, Could on-site fuel storage economically reduce power plant-gas grid dependence in pipeline constrained areas like New England?, The Electricity Journal, Volume 34, Issue 5, 2021, 106956, ISSN 1040-6190, https://doi.org/10.1016/j.tej.2021.106956
        'maintenance_cost': 0.01, # [CHF/kWh/year]
        },

    'ws':{ # ws (Wood storage) (piles of wood somewhere in the forest)
        'deployment':False,
        'force_asynchronous_prod_con': True,
        # 'deployment':False,
        'eta_chg_dchg': 1.0,
        'ws_gamma':0.0,
        'capacity_kWh_max':ws_cap*1e6 if ws_cap != 'inf' else 'inf',
        'chg_dchg_per_cap_max':0.1, # max. charge/discharge (kW) per storage cap (kWh) per timestep
        'initial_charge':ws_ic,
        'optimized_initial_charge': True, #optimize the intial=final sos. This disables initial_charge
        'lifetime':50,
        'interest_rate':interest_rate,
        'capex':0.0, # [CHF/(kWh)] --> costs are part of wood price
        'maintenance_cost': 0.0, # [CHF/kWh/year] --> costs are part of wood price
        },

    'hes':{ # hes (hydrogen energy storage) (large tank with hydrogen?)
        'deployment':False,
        'force_asynchronous_prod_con': force_asynchronous_storage,
        # 'deployment':False,
        'eta_chg_dchg':0.95, # 0.95 * 0.95 = 0.9025 round trip efficiency
        'hes_gamma':0.0,
        'capacity_kWh_max':hes_cap*1e6 if hes_cap != 'inf' else 'inf',
        'chg_dchg_per_cap_max':0.1, # max. charge/discharge (kW) per storage cap (kWh) per timestep
        'initial_charge': hes_ic,
        'optimized_initial_charge': True, #optimize the intial=final sos. This disables initial_charge
        'lifetime':25,
        'interest_rate':interest_rate,
        'capex':5.0, # [CHF/(kWh)] # Source: Merve Altuntas-Vahapo, Dogan Erdemir, Life cycle and economic assessment of physical hydrogen storage tanks: Comparative analysis from steel to composite systems
        'maintenance_cost': 0.01, # [CHF/kWh/year]
        },



    'biomass':{ # bm
        'deployment':True, # Must be set to True, if any of the biomass techs below is set to True
        # 'deployment':False,
        },


    
    'hydrothermal_gasification':{ # hg
        'deployment':False,
        # 'deployment':False,
        'color': '#3A880A',
        'efficiency': 0.6,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'om_cost': 0, #Carrier Consumption Cost
        'capital_cost': 8268, # Integration of Biomass Conversion into an Energy System (PSI)
        'maintenance_cost': 517, # [CHF/kW/year]  Integration of Biomass Conversion into an Energy System (PSI)
        'interest_rate': interest_rate
        },
    
    'anaerobic_digestion_upgrade':{ # agu
        'deployment':False,
        # 'deployment':False,
        'color': '#FF00FF',
        'efficiency': 0.3,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'om_cost': 0, #Carrier Consumption Cost
        'capital_cost': 1053, #  Integration of Biomass Conversion into an Energy System (PSI)
        'maintenance_cost': 93.75, # [CHF/kW/year]  Integration of Biomass Conversion into an Energy System (PSI)
        'interest_rate': interest_rate
        },
    
    'anaerobic_digestion_upgrade_hydrogen':{ # aguh
        'deployment':False,
        # 'deployment':False,
        'color': '#90037F',
        'fluid': False,
        'methane_percentage': 0.6,
        'efficiency_primary': 0.3,
        'efficiency_secondary': 0.8395,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'om_cost': 0, #Carrier Consumption Cost (electricity?)
        'capital_cost': 2068, # [CHF/kW chem LHV] # 1900,  Integration of Biomass Conversion into an Energy System (PSI)
        'maintenance_cost': 75, # [CHF/kW/year]  Integration of Biomass Conversion into an Energy System (PSI)
        'interest_rate': interest_rate
        },
    
    'anaerobic_digestion_chp':{ # aguc
        'deployment':False,
        # 'deployment':False,
        'color': '#90037F',
        'efficiency_electricity': 0.13,
        'efficiency_heat': 0.145,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'om_cost': 0,
        'capital_cost': 1776,  # Integration of Biomass Conversion into an Energy System (PSI)
        'maintenance_cost': 147, # [CHF/kW/year]  Integration of Biomass Conversion into an Energy System (PSI)
        'interest_rate': interest_rate
        },
    
    'wood_gasification_upgrade':{ # wgu
        'deployment':False,
        # 'deployment':False,
        'color':'#904D11',
        'efficiency': 0.625,
        'fluid': True,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'interest_rate': interest_rate,
        'capital_cost': 2315, # [CHF/kW chem LHV]  Integration of Biomass Conversion into an Energy System (PSI)
        'maintenance_cost': 10, # [CHF/kW/year]  Integration of Biomass Conversion into an Energy System (PSI)
        },
    
    'wood_gasification_upgrade_hydrogen':{ # wguh
        'deployment':False,
        # 'deployment':False,
        'color': '#C67125',
        'fluid': True,
        'methane_percentage': 0.6,
        'efficiency_primary': 0.625,
        'efficiency_secondary': 0.8395,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'om_cost': 0,
        'capital_cost': 2706, # [CHF/kW chem LHV]  Integration of Biomass Conversion into an Energy System (PSI)
        'maintenance_cost': 91, # [CHF/kW/year]  Integration of Biomass Conversion into an Energy System (PSI)
        'interest_rate': interest_rate
        },
    
    'wood_gasification_chp':{ # wguc
        # 'deployment':True,
        'deployment':False,
        'color': '#FF7800',
        'efficiency_electricity': 0.275,
        'efficiency_heat': 0.3625,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'om_cost': 0,
        'capital_cost': 3942, # Integration of Biomass Conversion into an Energy System (PSI)
        'maintenance_cost': 43.2, # [CHF/kW/year]  Integration of Biomass Conversion into an Energy System (PSI)
        'interest_rate': interest_rate
        },
    
    'hydrogen_production':{ # hydp
        'deployment':False,
        # 'deployment':False,
        'color': '#1A8FD2',
        'efficiency': 0.8,
        'capacity_kWh': 'inf',
        'lifetime': 25,
        'om_cost': 0,
        'capital_cost': 4090, #Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi 
        'maintenance_cost': 10, # [CHF/kW/year]
        'interest_rate': interest_rate
        },
    
    'chp_gt':{ # chp_gt
        'deployment':False,
        'deploy_existing':False, # 'If set to 'true', existing gas turbine will be deployable. [!!!NOT YET IMPLEMENTED]
        'kW_el_max':'inf',#tech_cap_default, # [kW_el] Maximum electrical power output of newly built CHP gas turbines
        'force_cap_max':False, # implement max. capacity (kW)
        'hv_gas_MJpkg':hv_gas, # [MJ/kg] Heating value (lower) of gas
        'eta_el':0.35,
        'htp_ratio':1.5, # [-] heat-to-power (htp) ratio (kW_h/kW_el)
        'gas_price_CHFpkWh':gas_price, # [CHF/kWh] price of gas
        'lifetime':25,
        'capital_cost':1350, # Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi
        'maintenance_cost': 5, # [CHF/kW/year] Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)
        'interest_rate':interest_rate,

        'allow_heat_export': True,
        'heat_export_subsidy': 1e-5
        },
    
    'gas_turbine_cp':{ # gtcp # cp = central plant
        # 'deployment':True,
        'deployment':False,
        'kW_el_max': 'inf',#tech_cap_default, # [kW_el] Maximum electrical power output; Forsthaus: 46MW
        'force_cap_max':False, # implement max. capacity (kW)
        'cap_min_use':0.0, # [-] Share of capacity to be forced [0.0-1.0]; Default: 0.0
        'hv_gas_MJpkg':hv_gas, # [MJ/kg] Heating value (lower) of gas
        'eta_el':0.35,
        'htp_ratio':1.5, # [-] heat-to-power (htp) ratio (kW_th/kW_el)
        # 'gas_price_CHFpkWh':gas_price, # [CHF/kWh] price of gas
        'lifetime':25,
        'capital_cost':1170.0, # [CHF/kW_el] Philippen et al. (2025). CoSi modelling assumptions. SWEET-CoSi
        'maintenance_cost': 40.1, # [CHF/kW/year]
        'interest_rate':interest_rate,
        },
    
    'steam_turbine':{ # st
        # 'deployment':True,
        'deployment':False,
        'kW_el_max': 'inf',#tech_cap_default, # [kW_el] Maximum electrical power output; Forsthaus: 27MW
        'force_cap_max':False, # implement max. capacity (kW)
        'grid_charges': 0.0, #Cost of grid usage for this electricity
        'cap_min_use':0.0, # [-] Share of capacity to be forced [0.0-1.0]; Default: 0.0
        'eta_el':0.35,
        'htp_ratio':1.5, # [-] heat-to-power (htp) ratio (kW_h/kW_el)
        'lifetime':25,
        'capital_cost':3500.0, # For 1MW power with the given cost function [CHF/kW_el] 3.50*(10^6)*(MW^1.2) Kumar, R., Sharma, A.K. & Tewari, P.C. Cost analysis of a coal-fired power plant using the NPV method. J Ind Eng Int 11, 495–504 (2015). https://doi.org/10.1007/s40092-015-0116-8
        'maintenance_cost': 10, # [CHF/kW/year]
        'interest_rate':interest_rate,   

        'allow_heat_export': True,
        'heat_export_subsidy': 1e-5
     
        },
    
    'wood_boiler_sg':{ # wbsg # converting wood to steam; must be coupled with steam turbine : Wood boiler steam Generator
        # 'deployment':True,
        'deployment':False,
        'kW_h_max': 'inf',#tech_cap_default, # [kW_th] Maximum power output in the form of steam
        'force_cap_max':False, # implement max. capacity (kW)
        'wood_input_cap_type':'free', # Options: 'free', 'max', 'fixed'; type of input capacity (kg wood) constraint (alternative max kW-capacity)
        'wood_input_cap_kg':112e6, # [kg] Annual wood input capacity (only relevant for wood_input_cap_type 'max' or 'fixed')
        'cap_min_use':0.0, # [-] Share of capacity use to be forced [0.0-1.0]; Default: 0.0
        'hv_wood_MJpkg':hv_wood, # [MJ/kg] Heating value (lower) of wood
        'eta':0.80,
        'wood_price_CHFpkg':wood_price, # [CHF/kg] price of wood
        'lifetime':25,
        'capital_cost':150*30, # [CHF/kW_th] # TO BE VERIFIED https://www.energie-experten.org/heizung/blockheizkraftwerk-bhkw/blockheizkraftwerk-kosten
        'maintenance_cost': 5, # [CHF/kW/year]
        'interest_rate':interest_rate,
        },

    'oil_boiler_cp':{ # obcp
        'deployment':False,
        # 'deployment':False,
        'kW_th_max':'inf',
        'hv_oil_MJpkg':hv_oil, # 42.9, # [MJ/kg] Heating value (lower) of oil
        'eta':0.85,
        'oil_price_CHFpl':oil_price, # 1.00, # [CHF/l] Oil price; see: https://www.migrol.ch/de/energie-w%C3%A4rme/heiz%C3%B6lpreisentwicklung/preisindex/
        'lifetime':25,
        'interest_rate':interest_rate,
        'capex':221, # [CHF/kW] Source: Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW system
        'maintenance_cost': 1.6, # [CHF/kW/year] Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW system
        },

    'electric_heater_cp':{ # ehcp
        'deployment':False,
        'kW_th_max':'inf',
        'eta':0.98,
        'lifetime':30,
        'interest_rate':interest_rate,
        'capex':100.0, # Estimate needs to be adjusted manually
        'maintenance_cost': 0.5, # [CHF/kW/year]
        },

    'wood_boiler_cp':{ # wbcp
        'deployment':False,
        # 'deployment':False,
        'kW_th_max': 'inf',
        'hv_wood_MJpkg':hv_wood, # [MJ/kg] Heating value (lower) of wood
        'eta':0.85,
        'lifetime':25,
        'interest_rate':interest_rate,
        'capex':439, # [CHF/kW] # Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW wood chip boiler
        'maintenance_cost': 6.25, # [CHF/kW/year] Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob)  costs for 2000kW wood chip boiler
        },

    'deep_geothermal':{ # deep geothermal energy
        'deployment':False,
        'kW_th_max':'inf', # [kW_th] Maximum heat output
        'capex': 25000.0, # [CHF/kWth] personal communication
        'maintenance_cost': 0.0,
        'lifetime':50,
        'co2_intensity':0.0, # [kgCO2/kWh]
        'interest_rate':interest_rate,
        },

    'heat_demand_manual':{ # hdm / d_h_m
        'deployment':False,
        'timeseries_file_path': '',
        'demand_mode': 'file', #'const' or 'file'
        'constant_value': 0.0, # kW
        },


    'waste_heat':{ # wh #The parameters of waste_heat can be lists! #If the parameters are lists, they must all be of the same length, but deployment
        'deployment':False,
        'capex': 0.0,
        'maintenance_cost': 0.0,
        'lifetime':25,
        'timeseries_file_path': '',
        'co2_intensity':0.0, # [kgCO2/kWh]
        'tariff_CHFpkWh': wh_tariff, # [CHF / kWh]
        'interest_rate':interest_rate,
        },

    'waste_heat_low_temperature':{ # whlt #The parameters of waste_heat can be lists! #The parameters of waste_heat can be lists! #If the parameters are lists, they must all be of the same length, but deployment
        'deployment':False,
        'capex': 0.0,
        'maintenance_cost': 0.0,
        'lifetime':25,
        'timeseries_file_path': '',
        'co2_intensity':0.0, # [kgCO2/kWh]
        'tariff_CHFpkWh': whlt_tariff, # [CHF / kWh]
        'interest_rate':interest_rate,
        },

    
    'gas_boiler_cp':{ # gbcp
        'deployment':False,
        # 'deployment':False,
        'kW_th_max':'inf',
        'hv_gas_MJpkg':hv_gas, # 46.0, # [MJ/kg] Heating value (lower) of gas
        'eta':0.9,
        'gas_price_CHFpkWh':gas_price, # [CHF/kWh] price of gas
        'lifetime':25,
        'interest_rate':interest_rate,
        # 'replacement_factor':fhrp/100,
        'capex':160, # [CHF/kW_th] Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW gas boiler
        'maintenance_cost': 3.95, # [CHF/kW/year] Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW gas boiler
        },

    
    'waste_to_energy':{ # wte
        # 'deployment':True,
        'deployment':False,
        'kW_el_max': 'inf',#tech_cap_default, # [kW_el] Maximum electrical power output; Forsthaus: 16MW #
        'force_cap_max':False, # implement max. capacity (kW) #
        'cap_min_use':0.0, # [-] Share of capacity to be forced [0.0-1.0]; Default: 0.0
        'hv_msw_MJpkg':hv_msw, # [MJ/kg] Heating value (lower) of municipal solid waste
        'eta_el':0.35,
        'htp_ratio':1.5, # [-] heat-to-power (htp) ratio (kW_h/kW_el)
        'msw_price_CHFpkg':msw_price, # [CHF/kg] price of msw (will be negative --> revenue)
        'lifetime':25,
        'capital_cost':5203.0*1.5, #2000 [CHF/kW_el] # DEM Parameterdatenbank Average of 3 real KVA plant costs and 2 reference estimates
        'maintenance_cost': 119, # [CHF/kW/year]
        'interest_rate':interest_rate,        
        },
    
    'heat_pump_cp_lt':{ # hpcplt
        # 'deployment':True,
        'deployment':False,
        'kW_th_max': 'inf',#tech_cap_default,
        'force_cap_max':False, # implement max. capacity (kW)
        'cap_min_use':0.0, # [-] Share of capacity to be forced [0.0-1.0]; Default: 0.0
        'cop':8.0,
        'lifetime':25,
        'capital_cost':730.0, # [CHF/kW_th] # Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW Water-Water heat pump without heatsource (ground water connection)
        'maintenance_cost': 5.025, # [CHF/kW/year] Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW Water-Water heat pump
        'interest_rate':interest_rate,   
        },

    'heat_pump_cp':{ # hpcp #The parameters of heat_pump_cp can be lists to define several instances (one list entry per instance)! #All lists must have the same length; single values apply to all instances
        # 'deployment':True,
        'deployment':False,
        'kW_th_max': 'inf',#tech_cap_default,
        'force_cap_max':False, # implement max. capacity (kW)
        'cap_min_use':0.0, # [-] Share of capacity to be forced [0.0-1.0]; Default: 0.0
        'lifetime':25,
        'capital_cost':1230.0, # [CHF/kW_th] # Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW Water-Water heat pump
        'maintenance_cost': 5.025, # [CHF/kW/year] # Heizkostenrechner vom IGE, V008 (Lauber IWISA, TEP Martin Jakob) costs for 2000kW Water-Water heat pump
        'interest_rate':interest_rate,
        'cop_mode': 'temperature_based', #option 'temperature_based', 'constant', 'from_file', 'from_file_adjusted_to_spf'
        'cop_timeseries_file_path': "",
        'cop_constant_value': 3.0,
        'spf_to_target': 3.5,
        'cop_source_temperature': 'air_temperature', #choices: 'constant_temperature', 'air temperature'
        'cop_source_constant_temperature_value': 5,
        'cop_hot_temperature': 'constant_temperature',
        'cop_hot_temperature_constant_temperature_value': 70,
        'quality_factor': 0.5
        },

    'other':{ # other
        'deployment':True,
        'lifetime': 20 #affects renovations in manual scenarios
        },
              
    'scenarios':{
        # Requires mobility.enabled. Independent of the demand_side scenario.
        'traffic_electrification': False,
        'demand_side': False,
        # 'demand_side':True,
        'fossil_heater_retrofit':False,
        # 'fossil_heater_retrofit':True,
        'pv_integration':False,
        # 'pv_integration':True,
        'wind_integration':False,
        # 'wind_integration':True,
        # Manual TES: runs as scenario_battery_plus_thermal_energy_storage with
        # only tes_decentralised (size: thermal_energy_storage_scenario);
        # ignored (with a warning) in optimisations:
        'thermal_energy_storage':False,
        # 'thermal_energy_storage':True,
        'nuclear_phaseout':False,
        # 'nuclear_phaseout':True,
        # Manual BES: runs as scenario_battery_plus_thermal_energy_storage with
        # only bes (size: battery_energy_storage_scenario); not together with
        # thermal_energy_storage (use the combined scenario for both);
        # ignored (with a warning) in optimisations:
        'battery_energy_storage': False,
        # 'battery_energy_storage': True,

        # Manual surplus-driven controller for the combined storage system
        # (ignored with a warning in optimisations):
        'scenario_battery_plus_thermal_energy_storage': False,

        },

    # Settings for the combined battery and thermal energy storage scenario:
    'scenario_battery_plus_thermal_energy_storage': {
        'electricity_supply_order': [
            'solar_pvrooftop', 'solar_pvalpine', 'wind_power', 'biomass', 'hydro_power',
        ],
        # Size [kWh] and initial charge [-] of each storage in this scenario.
        # They define the storage's size and its cost in the simulation; the
        # technologies' capacity_kWh_max is only the optimiser's maximum and is
        # not used here. A storage takes part if its technology is deployed
        # and its capacity_kWh is > 0 (> 0 with deployment False is an error).
        'storages': {
            'bes': {'capacity_kWh': 0.0, 'initial_charge': 0.0},
            'tes_decentralised': {'capacity_kWh': 0.0, 'initial_charge': 0.0},
        },
        'storage_priority': {
            'charge': ['bes', 'tes_decentralised'],
            'discharge': ['tes_decentralised', 'bes'], # tes will only provide heat and never electricity
        },
        # Additional HP input must exceed this electrical-power threshold.
        # Provisional value; 0.0 disables the threshold. Not a space-heating limit.
        'heat_pump_tes_min_electric_power_kW': 1.0,
        # Total HP thermal-power limit for TES dispatch relative to its annual
        # building-heating peak. 1.0 uses that peak; >1 assumes capacity reserve.
        'heat_pump_tes_capacity_factor': 1.0,
    },
                             
    'optimisation':{ # note: objective weights will be overriden in case of pareto front computation (i.e. toggle_create_pareto_monetary_vs_co2 = True)
        'enabled':False,
        'pareto_monetary_co2':False, # Compute Pareto front; overrides objective weights below; optimisation must be enabled (True)
        'N_pareto':6, # Number of points on the Pareto Front (min. 2)
        'objective_monetary':1.0, # 0.00001 NOTE: When optimising for emissions, make objective_monetary a small value (1e-5) as opposed to 0. Otherwise it can result in "artificial solutions", e.g. implementing capactiy that is not used, resulting in disproportionately large costs.
        'objective_co2':0.0,
        'objective_ess':0.0, # energy self-sufficiency
        'objective_tss':0.0, # thermal self-sufficiency
        'calliope_energy_scaling_factor': 1.0, #scales all the energy values by a constant factor e.g. kW -> MW
        'bigM_value':1e6, # Default: 1e9; cost of unmet demand; large value makes model convergence slow; https://calliope.readthedocs.io/en/stable/user/building.html#allowing-for-unmet-demand
        'solver': 'gurobi', #'cbc'
        'solver_option_NumericFocus':1, # Default: 0; https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#parameternumericfocus
        'solver_option_TimeLimit':36000, # [s] 'Infinity', # Default: 'Infinity'; https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#timelimit
        'solver_option_Presolve':-1, # Default: -1; https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#presolve
        'solver_option_Aggregate':1, # Default: 1; https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#aggregate
        'solver_option_FeasibilityTol':1e-6, # Default: 1e-6; https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#feasibilitytol
        'solver_option_IntFeasTol':1e-5, # [-] Default: 1e-5; accepted deviation of integer/binary variables from an integer value (Gurobi range: 1e-9 to 1e-1); also sets the limit of the check 'national generation before import'; https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#intfeastol
        'solver_option_MIPGap':1e-4, # [-] Default: 1e-4; https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#mipgap
        'solver_option_Threads':0, # [-] Number of solver threads; Default: 0 (automatic, i.e. all cores); https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#threads
        'MIPGap_increase':False, # [-] If set to True, MIPGap will be increased to 0.01 if a storage technology is activated in order to avoid numerical problems.
        'save_math_model':False, # math. model formulations in .lp file; can take long to produce and result in large file;
        'save_calliope_files':False, # Print Calliope input and results in csv files
        },
    
    'simulation':{
        'number_of_days':365, # Simulation timeframe, starting on 1 Jan
        'district_number':com_nr,
        # 'data_year':2016, # Options: 2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023
        'generate_plots':toggle_plot,
        'save_results':toggle_save_results,
        'allow_temperature_data_gaps':False, # If True, gaps in the temperature data only give a warning instead of an error (heat pump COP 2.0 in these hours)
        # 'results_dir':''
        # 'timeframe':['2050-01-01', '2050-01-31'], # NOT YET IMPLEMENTED
        # 'ts_resolution':60 # [min] timestep resolution # NOT YET IMPLEMENTED
        },
    
    'mobility': {
        'enabled': True,  # Include passenger cars in every run unless explicitly disabled.
        'ev_flexibility': True,  # Joint BEV and PHEV charging flexibility.
        # Empty: national stock-based mix for self.simulation_year (BFS history,
        # BFE 2023 forecast). See the source tables at the top of this file.
        # A complete five-drive percentage dictionary overrides the year defaults.
        'baseline_shares_percent': {},
        # BEV only. Remaining vehicle-km follow the relative non-BEV baseline mix.
        # Used only when scenarios.traffic_electrification is True.
        # None: retain the selected year's mix. Explicit 0..100 overrides BEV.
        'scenario_bev_share_percent': None,
    },

    'demand_side':{ # only applies if ['scenarios]['demand_side'] == True
        'simulation_year':{
            'type':'current', # Options: 'current', 'future'
            'future_year': 2050, # Only relevant if type == future; Options: '2030', '2035', '2040', '2050'
            },
        # 'year': 2023, # Options: 2023, 2030, 2040, 2050
        # Vehicle electrification and charging flexibility are configured only
        # under mobility and scenarios.traffic_electrification.

        'total_renovation': True,
        'use_constant_total_renovation_rate': True,
        'renovation_scenario' : 'renovation_low',
        'constant_total_renovation_rate': 0.018,
        'total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios': {
            'v_h_eh' : 0.0, 'v_h_hp' : 0.8, 'v_h_dh' : 0.05, 'v_h_gb' : 0.05, 'v_h_ob' : 0.05,
            'v_h_wb' : 0.05, 'v_h_solar' : 0.0, 'v_h_other' : 0.0 },
        'total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios': {
            'v_hw_eh' : 0.05, 'v_hw_hp' : 0.95, 'v_hw_dh' : 0.0, 
            'v_hw_gb' : 0.0, 'v_hw_ob' : 0.0, 'v_hw_wb' : 0.0, 
            'v_hw_solar' : 0.0, 'v_hw_other' : 0.0 },
        
        'heat_generator_renovation': True, #retrofit old heat generators. Affects buildings without total renovation. 
                        # Only has effects when optimization is enabled. Forces a CAPEX for one-to-one replacement.
        'act_on_fossil_heater_retrofit': False,
        
        'dr_flexibility_building_inertia': False, # demand response (DR) flexibility from building inertia; only active in combination with optimisation.
        'dr_flexibility_building_inertia_dT': 2.0, # [degC] accepted deviation (upwards and downwards) from reference room temperate.
        'dr_flexibility_building_inertia_share': 1.0, # [-] Share of buildings to participate in demand response from building inertia flexibility. These buildings will accordingly have to be supplied by flexibility-enabled techs (e.g., hp, dh); For a fair comparison, an optimisation without flex. can be comptuted first, then these shares of flex techs used here.; Ensure that the max. capacities of the respecitve technologies are chosen large enough.
        'dr_flexibility_building_inertia_heating_systems': { # Specifies which heating systems are used for demand response; only the thermal inertia of the respecitve buildings is considered
            'heat_pump': True,
            'district_heating': True, # All sources supplying the DHN will be used for DR.
            },
        'dr_flexibility_building_inertia_max_overheating_rate': { # Defines metric to be used for maximum overheating rate (i.e., charging rate of virtual storage); only one can be set to True
            'max_heating_system_cap':False, # [-] Use the capacity (kWh) of the heating system (e.g., heat pump) as the limiting value
            'max_virtual_storage_loss_rate':True, # [-] Use the max. loss rate (kWh_charged / kWh_storage_cap) of the virtual storage as limiting value (more conservative)
            },
        },

    'nuclear_phaseout':{
        'nuclear_power_plant_powers' :[1010, 1233, 365, 365], #Gösgen, Leibstadt, Beznau I, Beznau II
        'nuclear_power_plant_shutdown_years' :[2039, 2045, 2033, 2032],#Gösgen, Leibstadt, Beznau I, Beznau II
    },

    'fossil_heater_retrofit':{
        'electric_boiler_replacement_factor' : ehrp/100, #in fossil heater retrofit scenario, share of electric_heaters that are replaced
        'gas_boiler_replacement_factor' : fhrp/100, #in fossil heater retrofit scenario, share of gas_boilers that are replaced
        'oil_boiler_replacement_factor' : fhrp/100, #in fossil heater retrofit scenario, share of oil_boilers that are replaced
    },

    'pv_integration':{
        'pv_techs_to_act_on': [
            'solar_pvrooftop'
            ],
        'potential_integration_factor' : {
            # one factor per rooftop roof group (NUM_GROUPS = 10, groups 0-9):
            'solar_pvrooftop': [pvpf/100]*10
            }, 
    },

    'wind_integration':{
        'potential_integration_factor' : wppf/100, #Potential integration factor for wind
    },

    # Size and initial charge of tes_decentralised in the 'thermal_energy_storage'
    # scenario (used as scenario_battery_plus_thermal_energy_storage.storages;
    # capacity_kWh_max of tes_decentralised is only the optimiser's maximum):
    'thermal_energy_storage_scenario': {
        'capacity_kWh': 0, # [kWh] must be set (> 0) when the scenario is used
        'initial_charge': 0.0, # [-] energy stored initially is not paid for (no cyclic condition in manual scenarios)
    },

    # Size and initial charge of bes in the 'battery_energy_storage' scenario
    # (used as scenario_battery_plus_thermal_energy_storage.storages;
    # capacity_kWh_max of bes is only the optimiser's maximum):
    'battery_energy_storage_scenario': {
        'capacity_kWh': 1e4,
        'initial_charge': 0.0, # [-] energy stored initially is not paid for (no cyclic condition in manual scenarios)
    },
    
    'supply':{
        # ETH energy-to-distance calibration; provisional, not a verified ETH parameter.
        'eth_reference_consumption_kWhp100km': 20.2,  # [kWh/100 km]
        # BEV real-world electricity demand, independently of ETH calibration.
        'ev_consumption_kWhp100km': 20.2,  # [kWh/100 km] https://publications.tno.nl/publication/34637385/ASSFmq/TNO-2020-R11664.pdf#page=7
        'petrol_consumption_Lp100km': 6.9,  # [L/100 km] https://mobilitaetspanel.ifv.kit.edu/downloads/Bericht_MOP_22_23.pdf#page=75
        'diesel_consumption_Lp100km': 6.6,  # [L/100 km] https://mobilitaetspanel.ifv.kit.edu/downloads/Bericht_MOP_22_23.pdf#page=75
        'phev_petrol_consumption_Lp100km': 4.0,  # [L/100 km] https://mobilitaetspanel.ifv.kit.edu/downloads/Bericht_MOP_21_22.pdf#page=102
        'phev_diesel_consumption_Lp100km': 4.0,  # [L/100 km] Diesel PHEV are not considered as they dont appear in the statistics. The value is set to the same as petrol PHEV for consistency.
        'phev_petrol_consumption_kWhp100km': 10.6,  # [kWh/100 km] https://mobilitaetspanel.ifv.kit.edu/downloads/Bericht_MOP_21_22.pdf#page=102
        'phev_diesel_consumption_kWhp100km': 10.6,  # [kWh/100 km] Diesel PHEV are not considered as they dont appear in the statistics. The value is set to the same as petrol PHEV for consistency.
        # Passenger-car consumption: BFE 2023 new-car norms, Table 3, p. 24.
        # https://pubdb.bfe.admin.ch/de/publication/download/11780#page=24
        # ETH charging energy / EV consumption gives equivalent vehicle-km.
        # PHEV fuel AND electricity values are used directly per total distance.
        # 'ev_consumption_kWhp100km': 17.99,
        # 'petrol_consumption_Lp100km': 6.68,  # includes non-plug-in HEV
        # 'diesel_consumption_Lp100km': 6.28,  # includes non-plug-in HEV
        # PHEV fuel: EC COM(2024) 122, Table 3, real-world means (2021 cars).
        # https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:52024DC0122
        # 'phev_petrol_consumption_Lp100km': 5.97,
        # 'phev_diesel_consumption_Lp100km': 5.83,
        # PHEV electricity: provisional midpoint of the reported typical
        # 5-10 kWh/100 km charged (PHEV_Realverbrauch.pdf, pp. 25-26).
        # Not a measured fleet mean or fuel-specific result. Charging-loss
        # boundary remains unverified; no additional loss factor is applied.
        # 'phev_petrol_consumption_kWhp100km': 7.5,
        # 'phev_diesel_consumption_kWhp100km': 7.5,
        # BAFU Jan. 2026 Table 1: heating values, densities, direct fossil CO2.
        # https://www.bafu.admin.ch/dam/de/sd-web/NlGIhzJ8OW0t/Faktenblatt_CO2-Emissionsfaktoren_01-2026_DE.pdf
        'hv_petrol_MJpkg': 42.6,
        'density_petrol_kgpl': 0.737,
        'hv_diesel_MJpkg': 43.0,
        'density_diesel_kgpl': 0.830,
        'co2_petrol_combustion_kgpl': 2.32,
        'co2_diesel_combustion_kgpl': 2.62,
        # BFE/tree ze 2025 Table 4.2, PDF p. 27: well-to-tank fossil CO2.
        # https://pubdb.bfe.admin.ch/de/publication/download/12224#page=27
        'co2_petrol_upstream_kgpl': 0.461,
        'co2_diesel_upstream_kgpl': 0.437,
        # Traffic fuel costs and vehicle manufacturing are outside version 1.
        
        #Oil
        'hv_oil_MJpkg':hv_oil, # [MJ/kg] Heating value (lower) of oil
        'oil_price_CHFpl':oil_price, # [CHF/l] Oil price
        'oil_import':True,
        'co2_content_oil': 0.301,

        #Gas
        'hv_gas_MJpkg':hv_gas, # [MJ/kg] Heating value (lower) of gas
        'gas_price_CHFpkWh':gas_price, # [CHF/kWh] price of gas
        'gas_import':True,
        'co2_content_gas': 0.228, # [kgCO2/kWh]

        #Wood
        'hv_wood_MJpkg':hv_wood, # [MJ/kg] Heating value (lower) of wood
        'wood_price_CHFpkg_local':wood_price, # [CHF/kg] price of wood (local)
        'wood_price_CHFpkg_imported':wood_price, # [CHF/kg] price of wood (imported)
        'wood_import':True, # if set to True, wood can be imported
        'co2_content_local_wood': 0.027, # [kgCO2/kWh]
        'co2_content_imported_wood': 0.027, # [kgCO2/kWh] #TODOTODO find value

        #Wet biomass
        'co2_content_wet_biomass': 0.0,

        #Municipal solid waste
        'hv_msw_MJpkg':hv_msw, # [MJ/kg] Heating value (lower) of municipal solid waste
        'msw_price_CHFpkg':msw_price, # [CHF/kg] price of municipal solid waste (msw); negative because it is a revenue.
        'msw_share_fossile': 0.478, # https://www.bafu.admin.ch/dam/en/sd-web/NlGIhzJ8OW0t/CO2_Emissionsfaktoren_THG_Inventar.pdf 
        'co2_content_msw': 0.3312, #co2 content of msw # https://www.bafu.admin.ch/dam/en/sd-web/NlGIhzJ8OW0t/CO2_Emissionsfaktoren_THG_Inventar.pdf
        'annual_msw_supply':'inf', # [kg] Annual municipal solid waste supply; Options: float value or 'inf'

        },
    }

# -----------------------------------------------------------------------------
# Sources for input data:
# Heating values (oil, gas, wood): Gesamtenergiestatistik 2022, Appendice 2
#   https://www.bfe.admin.ch/bfe/de/home/versorgung/statistik-und-geodaten/energiestatistiken/gesamtenergiestatistik.html
