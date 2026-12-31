# -*- coding: utf-8 -*-
"""
Created on Fri Aug 18 12:43:27 2023

@author: UeliSchilt
"""

import pandas as pd
# import os
import sys
import numpy as np
# import matplotlib.pylab as plt
import time
import copy
import warnings

from district_energy_model import dem_costs, dem_techs
from district_energy_model import dem_demand
from district_energy_model import dem_mobility
from district_energy_model import dem_hp_cop_calculation
from district_energy_model import dem_helper
from district_energy_model import dem_energy_balance as dem_eb
from district_energy_model import dem_output
from district_energy_model import dem_scenarios
from district_energy_model import dem_supply
from district_energy_model import dem_constants as C
# from district_energy_model import dem_emissions
from district_energy_model import dem_create_custom_district
from district_energy_model import dem_flexibility
from district_energy_model import dem_solar_preprocessing_switzerland
from district_energy_model.techs import dem_tech_national_generation as dem_nat

from district_energy_model import dem_district_tes_availability_switzerland

from warnings import simplefilter
simplefilter(action="ignore", category=pd.errors.PerformanceWarning)
pd.options.mode.chained_assignment = None

# pd.options.mode.chained_assignment = None

class DistrictEnergyModel:
    
    """
    Builds an energy model of a district/community/municipality which can be
    used to emulate different scenarios.
    """
       
    def __init__(self,
                 paths,
                 arg_com_nr,
                 scen_techs,
                 hist_data_year = C.HIST_DATA_YEAR_DEFAULT,
                 current_year = C.CURRENT_YEAR,
                 toggle_energy_balance_tests = True
                 ):
        
        """
        Loads and prepares the community data for further computations.
        
        Generates base scenario (as-is).
        
        Parameters
        ----------
            
        arg_df_com : pandas dataframe
            Dataframe containing information about the selected community.
            (1 row per building)
        arg_df_meta : pandas dataframe
            Dataframe containing meta information about each community.
            (1 row per community)
        arg_com_name : string
            Name of community/district/municipality
        base_tech_data : dict
            Dictionary contianing metrics about technologies used in base
            scenario (e.g. heat pump COP).

        Returns
        -------
        n/a
        """
    
        
        """--------------------------------------------------------------------
        Prepare input:
        """
        self.paths = paths

        # Configuration as given by the user (saved to scen_techs.yaml); the
        # run adds derived values to scen_techs and changes some settings:
        self.scen_techs_input = copy.deepcopy(scen_techs)
        
        # Selected community/ custom scenario:
        self.com_nr = arg_com_nr
        
        # Years:
        self.hist_data_year = hist_data_year
        self.current_year = current_year
        self.simulation_year = current_year        
        
        if (
                scen_techs['scenarios']['demand_side']
                and scen_techs['demand_side']['simulation_year']['type'] == 'future'
                ):
            self.simulation_year =\
                scen_techs['demand_side']['simulation_year']['future_year']
                
        print(f"\nSimulated year: {self.simulation_year}")
        print(f"\nWeather data year: {self.hist_data_year}")

        # Switch energy balance tests ON/OFF:
        self.toggle_energy_balance_tests = toggle_energy_balance_tests

        # National generation: check configuration (e.g. conflicts with local
        # techs) and get local techs replaced by national generators:
        dem_nat.check_national_generation_config(scen_techs)
        self.national_counterparts = dem_nat.get_local_counterparts(scen_techs)

        # Split of the electricity export among the generators: check input
        # (also used by the base scenario):
        dem_helper.check_electricity_export_allocation(scen_techs)

        self.com_nr_majority = copy.deepcopy(self.com_nr)

        if scen_techs['meta_data']['custom_district']['implemented'] == True:
            custom_district_name = scen_techs['meta_data']['custom_district']['custom_district_name']
            
            (
                self.com_nr,
                self.com_nr_majority,
                self.com_name_,
                self.com_kt,
                self.df_meta,
                self.df_com_yr,
                self.com_percent,
                self.com_percent_2
                ) = dem_create_custom_district.create_district(
                self.paths,
                scen_techs
                )
                    
            print(f"\nCustom district: {custom_district_name} (part of {self.com_name_})")
        
        else:
            # Check before loading data (the data does not contain these):
            if self.com_nr in C.munics_omit:
                raise ValueError(
                    f"Municipality number {self.com_nr} is on the list of "
                    "municipalities to omit (see dem_constants.py).")
            (
                self.com_name_, self.com_kt, self.df_meta, self.df_com_yr
                ) = dem_helper.get_com_files(
                    com_nr = self.com_nr,
                    master_data_dir = paths.simulation_data_dir,
                    com_data_dir = paths.com_data_dir,
                    # master_file = paths.master_file,
                    # meta_file = paths.meta_file
                    master_file_general = paths.master_file_general,
                    meta_file_general = paths.meta_file_general,
                    master_file_year = paths.master_file_year,
                    meta_file_year = paths.meta_file_year,
                )

                
            self.com_percent = []
            self.com_percent_2 = []
        
            print(f"\nMunicipality: {self.com_name_}")
        
        # Building period (GBAUP) for buildings without one (from GBAUJ or
        # the oldest period). Applied here so that all data paths get it
        # (master data, cached community file, custom district):
        self.df_com_yr = dem_demand.fill_building_period(self.df_com_yr)

        # Stop execution if munic is on the list to be omitted:
        if self.com_nr in C.munics_omit:
            print("Model aborted.")
            print(f"Munic {self.com_name_} not included in model as it is on the list "
                  "of municipalities to omit (see dem_constants.py).")
            raise ValueError("Municipality Number marked as to omit.")
        
        # Building and municipality data as loaded. The demand-side scenario
        # changes self.df_com_yr and self.df_meta in place, so they are
        # restored before each point of a pareto front:
        self.__df_com_yr_input = self.df_com_yr.copy(deep=True)
        self.__df_meta_input = self.df_meta.copy(deep=True)
        
        # National generation: storage hydro power must not be contained in
        # both the national profiles and the local hydro power:
        dem_nat.check_hydro_storage_counterpart(
            scen_techs,
            self.df_meta,
            self.com_nr,
            self.com_name_
            )
        
        # Input data directories:
        self.simulation_data_dir = paths.simulation_data_dir
        self.wind_power_data_dir = paths.wind_power_data_dir # location of wind power data (e.g. installed capacities per municipality)
        self.wind_power_profiles_dir = paths.wind_power_profiles_dir  # location of wind power hourly profile files
        self.ev_profiles_dir = paths.ev_profiles_dir # location of electric vehicle (ev) charging profiles
        
        sim_plt = scen_techs['simulation']['generate_plots']
        sim_res = scen_techs['simulation']['save_results']
        if sim_plt or sim_res:
            self.results_path = dem_helper.create_results_directory(
                paths.root_dir,
                paths.output_dir_name
                )
        else:
            self.results_path = 0

        df_simulation_profiles_general = pd.read_feather(self.simulation_data_dir + paths.profiles_file_general)
        df_simulation_profiles_year = pd.read_feather(self.simulation_data_dir + paths.profiles_file_year)
        
        self.df_profiles = dem_helper.get_df_simulation_profiles(
                df_simulation_profiles_general,
                df_simulation_profiles_year,
                )
            
        self.wind_power_cap_file = paths.wind_power_cap_file # installed wind power capacity [kW] per municipality
        self.wind_power_profile_file_annual = f"windtopo_{self.com_nr_majority}.feather" # feather-file containing generation profiles of wind power
        self.wind_power_profile_file_winter = f"windtopo_{self.com_nr_majority}_winter.feather" # feather-file containing generation profiles of wind power, with profiles favored for winter-production
        self.wind_power_national_profile_file = paths.wind_power_national_profile_file # Hourly profile of national wind power generation [kWh]
        self.ev_profile_cp_file = paths.ev_profile_cp_file # hourly charging load [kW]
        self.ev_profile_fe_file = paths.ev_profile_fe_file # daily flexible energy [kWh]
        self.ev_profile_pd_file = paths.ev_profile_pd_file # hourly upper power bound [kW]
        self.ev_profile_pu_file = paths.ev_profile_pu_file # hourly lower power bound [kW]
        
        # List to collect input data and write to a file at the end:
        self.list_input_data = []
            # Input data will be added in the form lists of the form:
            # ['parameter', parameter_value, 'description']
       
        #----------------------------------------------------------------------
        # Add data to input-parameter file:
        self.list_input_data.append(
            [
                'com_name',
                self.com_name_,
                'Name of community/district/municipality'
                ]
            )
        
        #----------------------------------------------------------------------
        # Heat demand info:
        self.yearly_heat_demand_col='space_heating_demand_estimation_kWh' # df column used for annual heat demand
        self.yearly_hot_water_demand_col='DHW_demand_estimation_kWh' # df column used for annual hot_water demand
        
        """--------------------------------------------------------------------
        Read and prepare data:
        """
       
        
        """--------------------------------------------------------------------
        Extract information about community:
        """
        # Latitude, longitude, and altitude of selected community:
        self.com_lat = self.df_meta.loc[
            self.df_meta['GGDENR'] == self.com_nr, 'Coord_lat_median'
            ].item()
        self.com_lon = self.df_meta.loc[
            self.df_meta['GGDENR'] == self.com_nr,'Coord_long_median'
            ].item()
        self.com_alt = self.df_meta.loc[
            self.df_meta['GGDENR'] == self.com_nr, 'altitude_median'
            ].item()
        
        self.list_input_data.append(['com_lat',self.com_lat,'latitude'])
        self.list_input_data.append(['com_lon',self.com_lon,'longitude'])
        self.list_input_data.append(['com_alt',self.com_alt,'altitude'])
        
        # Gaps in the temperature data (error, or warning if allowed); the
        # simulation year's temperatures are used for future demand:
        temperature_years = [self.hist_data_year]
        if self.simulation_year != self.current_year:
            temperature_years.append(self.simulation_year)
        dem_helper.check_temperature_data_gaps(
            weather_file=(
                paths.weather_data_delta_method_dir
                + str(self.com_nr_majority) + ".feather"
                ),
            years=temperature_years,
            allow_gaps=scen_techs['simulation']['allow_temperature_data_gaps'],
            )

        """--------------------------------------------------------------------
        Generate base scenario (as-is):
        """
        
        # print('\nGenerating Base Scenario')
        self.df_base, self.dict_yr_base = self.__generate_base_scenario(scen_techs) # results of base scenario
        
        """--------------------------------------------------------------------
        Binary variables to check model status
        """
        self.scenario_generated = False
        self.pareto_results_generated = False
        self.pareto_results_loaded = False

        # Optimised capacities (only available after an optimisation):
        self.df_capacities = None
        
    def __generate_base_scenario(self, scen_techs):
        """
        Generate the base scenario (as-is), which is the basis for other
        scenarios. This method will be run at class intialisation.
        
        Parameters
        ----------
            
        n/a

        Returns
        -------
        df_base : pandas dataframe
            Dataframe with resulting hourly values.
        dict_yr : dictionary
            Dictionary with reulting annual values.
        """
        
        """--------------------------------------------------------------------
        Initialise parameters:
        """
        
        df_base = pd.DataFrame(index = range(8760)) # dataframe for storing hourly results
        df_interim = pd.DataFrame(index = range(8760)) # dataframe for storing interim data
        
        """--------------------------------------------------------------------
        Initialise dict containing demand and tech instances:
        """
        
        self.tech_instances = {}

        """--------------------------------------------------------------------
        Create demand instance:
        """
        
        self.energy_demand = dem_demand.EnergyDemand(
            paths=self.paths,
            com_nr=self.com_nr,
            com_nr_majority=self.com_nr_majority
            )
        
        """--------------------------------------------------------------------
        Create resource supply instance:
        """
        
        self.supply = dem_supply.Supply(
            com_nr=self.com_nr,
            meta_file=self.df_meta,
            profiles_file=self.df_profiles,
            supply_tech_dict=scen_techs['supply']
            )
        
        
        """--------------------------------------------------------------------
        Heat Demand and Current Consumption:
        """
        
        self.energy_demand.compute_d_h_yr(
            df_meta=self.df_meta,
            df_com =self.df_com_yr
            )

        # Hourly heat demand:
        self.energy_demand.compute_d_h_hr(
            com_name=self.com_name_,
            com_nr_original=self.com_nr_majority,
            weather_year=self.hist_data_year, 
            )

        (
            hps_existings_cops,
            hps_new_cops,
            hps_one_to_one_replacement_cops,
            tot_heat_existing,
            tot_heat_new,
            tot_heat_one_to_one
            ) = dem_hp_cop_calculation.calculateCOPs(
            paths=self.paths,
            df_com_yr=self.df_com_yr, 
            quality_factor_ashp_new = scen_techs['heat_pump']['quality_factor_ashp_new'], 
            quality_factor_ashp_old = scen_techs['heat_pump']['quality_factor_ashp_old'],
            quality_factor_gshp_new = scen_techs['heat_pump']['quality_factor_gshp_new'], 
            quality_factor_gshp_old = scen_techs['heat_pump']['quality_factor_gshp_old'],
            com_nr = self.com_nr_majority,
            dem_demand = self.energy_demand,
            weather_year = self.hist_data_year,
            consider_renovation_effects=False,
            total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios =\
               scen_techs['demand_side']['total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios'],
            total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios =\
               scen_techs['demand_side']['total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios'],
            optimisation_enabled = scen_techs['optimisation']['enabled']
            )

        """--------------------------------------------------------------------
        Create placeholder for flexibility instance (can be used in optimisation):
        """
        self.building_inertia_flex = None
        
        hps_existings_cops, hps_new_cops, hps_one_to_one_replacement_cops= dem_techs.HeatPump.select_right_cop_mode(scen_techs, 
                              hps_existings_cops, 
                              hps_new_cops, 
                              hps_one_to_one_replacement_cops)



        """--------------------------------------------------------------------
        Create base tech instances:
        """

        # Create instances:        
        self.tech_heat_pump = dem_techs.HeatPump(scen_techs['heat_pump'])
        self.tech_heat_pump.set_cops_existing(hps_existings_cops)
        self.tech_heat_pump.set_cops_new(hps_new_cops)
        self.tech_heat_pump.set_cops_one_to_one_replacement(hps_one_to_one_replacement_cops)
        self.tech_heat_pump.set_tot_heats_for_cop_calculations(tot_heat_existing, tot_heat_new, tot_heat_one_to_one)
        
        self.tech_instances['heat_pump'] = self.tech_heat_pump

        self.tech_electric_heater = dem_techs.ElectricHeater(scen_techs['electric_heater'])
        self.tech_instances['electric_heater'] = self.tech_electric_heater
        
        self.tech_oil_boiler = dem_techs.OilBoiler(scen_techs['oil_boiler'])
        self.tech_instances['oil_boiler'] = self.tech_oil_boiler
        
        self.tech_gas_boiler = dem_techs.GasBoiler(scen_techs['gas_boiler'])
        self.tech_instances['gas_boiler'] = self.tech_gas_boiler
        
        self.tech_wood_boiler = dem_techs.WoodBoiler(scen_techs['wood_boiler'])
        self.tech_instances['wood_boiler'] = self.tech_wood_boiler
        
        self.tech_district_heating = dem_techs.DistrictHeating(
            scen_techs['district_heating'], 
            self.com_nr, 
            self.df_com_yr, 
            self.df_meta, 
            self.energy_demand
            )
        self.tech_instances['district_heating'] = self.tech_district_heating

        if not scen_techs['meta_data']['custom_district']['implemented']:
            pv_profile_and_capex_factors = (
                dem_solar_preprocessing_switzerland.obtain_com_roof_profile(
                    self.com_nr, 
                    scen_techs['solar_pvrooftop']['eta_overall'],
                    self.paths
                    )
                )
        else:
            com_nrs = list(self.com_percent_2.index)
            if (scen_techs['meta_data']['custom_district']['manual_district'] 
                and scen_techs['meta_data']['custom_district']['manual_district_df_solar_rooftop_profiles_path'] != None 
                and scen_techs['meta_data']['custom_district']['manual_district_df_solar_rooftop_profiles_path'] != ''
                and scen_techs['meta_data']['custom_district']['manual_district_df_solar_rooftop_building_data_path'] != None 
                and scen_techs['meta_data']['custom_district']['manual_district_df_solar_rooftop_building_data_path'] != ''):

                com_nrs_to_use = com_nrs + ["MANUAL"]
            else:
                com_nrs_to_use = com_nrs

            pv_profile_and_capex_factors = (
                dem_solar_preprocessing_switzerland.obtain_custom_district_roof_profile(
                    com_nrs_to_use,
                    scen_techs['meta_data']['custom_district']['EGID_List'],
                    scen_techs['solar_pvrooftop']['eta_overall'],
                    self.paths,
                    manual_district_df_solar_rooftop_profiles_path = scen_techs['meta_data']['custom_district']['manual_district_df_solar_rooftop_profiles_path'],
                    manual_district_df_solar_rooftop_building_data_path = scen_techs['meta_data']['custom_district']['manual_district_df_solar_rooftop_building_data_path']
                    )
                )

        solar_pv_rooftop_shares_occupied = [1.0 
                                            if i==0 
                                            else 0.0 
                                            for i in range(
                                                dem_solar_preprocessing_switzerland.NUM_GROUPS
                                                )]

        pv_rooftop_profiles = [pv_profile_and_capex_factors[k][0] for k in range(dem_solar_preprocessing_switzerland.NUM_GROUPS)]
        pv_rooftop_capex_numbers = [pv_profile_and_capex_factors[k][1] for k in range(dem_solar_preprocessing_switzerland.NUM_GROUPS)]

        solarthermal_rooftop_profiles = [scen_techs['solarthermal_rooftop']['eta_overall']* pv_profile_and_capex_factors[k][0]/(scen_techs['solar_pvrooftop']['eta_overall'])
                                          if k>0 else
                                           scen_techs['solarthermal_rooftop']['eta_overall']*pv_profile_and_capex_factors[k][0]/(dem_solar_preprocessing_switzerland.EFFICIENCY_TO_USE)
                                            for k in range(dem_solar_preprocessing_switzerland.NUM_GROUPS)]
        solarthermal_rooftop_share_occupied = [0.0 for i in range(dem_solar_preprocessing_switzerland.NUM_GROUPS)]
        solarthermal_rooftop_capex_numbers = pv_rooftop_capex_numbers

        self.tech_solar_pv_rooftop = dem_techs.SolarPVType(
            "pvrooftop",
            pv_rooftop_profiles,
            pv_rooftop_capex_numbers,
            solar_pv_rooftop_shares_occupied, 
            tech_dict = scen_techs['solar_pvrooftop'])
        self.tech_instances['solar_pvrooftop'] = self.tech_solar_pv_rooftop

        self.tech_solarthermal_rooftop = dem_techs.SolarThermalType(
            "solarthermalrooftop",
            "heat_hp",
            solarthermal_rooftop_profiles,
            solarthermal_rooftop_capex_numbers,
            solarthermal_rooftop_share_occupied,
            tech_dict = scen_techs['solarthermal_rooftop'],
            existing_installation_group = dem_solar_preprocessing_switzerland.EXISTING_SOLARTHERMAL_GROUP,
            excluded_fallback_groups = [dem_solar_preprocessing_switzerland.EXISTING_EPPS_GROUP])
        self.tech_instances['solarthermal_rooftop'] = self.tech_solarthermal_rooftop
        
        self.tech_solarthermal_rooftop.compute_v_h()
        self.tech_solarthermal_rooftop.compute_v_h_pot_base()
        self.tech_solarthermal_rooftop.compute_v_h_pot_remain()

        self.tech_solarthermal_rooftop.agregate_variables(only_potential = True)



        self.tech_wind_power = dem_techs.WindPower(
            wind_power_data_dir = self.wind_power_data_dir,
            wind_power_profiles_dir = self.wind_power_profiles_dir,
            wind_power_cap_file = self.wind_power_cap_file,
            wind_power_profile_file_annual = self.wind_power_profile_file_annual,
            wind_power_profile_file_winter = self.wind_power_profile_file_winter,
            wind_power_national_profile_file = self.wind_power_national_profile_file,
            com_name = self.com_name_,
            # com_nr = self.com_nr,
            com_nr = self.com_nr_majority,
            com_percent = self.com_percent,
            com_percent_2 = self.com_percent_2,
            tech_dict = scen_techs['wind_power'],
            )
        self.tech_instances['wind_power'] = self.tech_wind_power
            
        self.tech_hydro_power = dem_techs.HydroPower(scen_techs['hydro_power'])
        self.tech_instances['hydro_power'] = self.tech_hydro_power
        
        self.tech_biomass = dem_techs.Biomass(scen_techs['biomass'])
        self.tech_instances['biomass'] = self.tech_biomass
        
        self.tech_grid_supply = dem_techs.GridSupply(
            self.paths,
            scen_techs['grid_supply'],
            com_nr = self.com_nr_majority,
            simulation_year = self.simulation_year
            )
        self.tech_instances['grid_supply'] = self.tech_grid_supply

        self.tech_grid_export = dem_techs.GridExport(
            self.paths,
            scen_techs['grid_export']
            )
        self.tech_grid_export.initialise_zero(365)
        self.tech_instances['grid_export'] = self.tech_grid_export

        if dem_nat.is_deployed(scen_techs):
            self.tech_national_generation = dem_techs.NationalGeneration(
                data_dir = dem_nat.resolve_data_dir(
                    scen_techs['national_generation']['data_dir'],
                    self.paths.root_dir,
                    self.paths.national_generation_dir
                    ),
                com_nr = self.com_nr,
                com_percent_2 = self.com_percent_2,
                tech_dict = scen_techs['national_generation'],
                grid_supply = self.tech_grid_supply
                )
            self.tech_instances['national_generation'] = self.tech_national_generation

        self.tech_other = dem_techs.Other(0)
        self.tech_instances['other'] = self.tech_other

        
        #----------------------------------------------------------------------
        # Compute primary energy source for heating based on GWR data:
        
        self.energy_demand.compute_d_h_hr_mix(
            df_meta = self.df_meta,
            tech_instances=self.tech_instances
            )
        
        """--------------------------------------------------------------------
        Electricity Demand and Current Consumption Data:
        """
        # Annual electricity demand ("household" (hh) demand, i.e. w/o heating):
        self.energy_demand.compute_d_e_baseline_yr(
            self.df_meta,
            self.com_nr
            )

        # Hourly electricity demand ("household" (hh) demand, i.e. w/o heating):
        self.energy_demand.compute_d_e_baseline_hr(
            df_profiles = self.df_profiles,
            com_kt = self.com_kt
            )
        
        # Electricity demand for heating (hourly and annual):
        self.energy_demand.compute_d_e_h(self.tech_instances)
        
        # Electricity demand for electric vehicles (0 in base scenario):
        tmp_d_e_ev = [0]*8760        
        self.energy_demand.update_d_e_ev_cp(tmp_d_e_ev, 365)
        self.energy_demand.update_d_e_ev_pd(tmp_d_e_ev)
        self.energy_demand.update_d_e_ev_pu(tmp_d_e_ev)
        self.energy_demand.update_d_e_ev(tmp_d_e_ev)
        
        # Total electricity demand (hourly and annual):
        self.energy_demand.compute_d_e()
        # A mobility-enabled base includes today's complete drive mix.
        self.__configure_mobility(scen_techs)
        
        """--------------------------------------------------------------------
        Reset unmet demand:
        """ 
        self.energy_demand.reset_d_e_unmet()
        self.energy_demand.reset_d_h_unmet()
        self.energy_demand.reset_d_h_unmet_dhn()
            
        """--------------------------------------------------------------------
        Solar PV Potentials and Current Consumption:
        """ 
        
        self.tech_solar_pv_rooftop.compute_v_e()
        self.tech_solar_pv_rooftop.compute_v_e_pot_base()
        self.tech_solar_pv_rooftop.compute_v_e_pot_remain()
        self.tech_solar_pv_rooftop.agregate_variables(only_potential = True)
        
        """--------------------------------------------------------------------
        Wind Potentials and Current Consumption:
        """
        # Get currently installed wind power:
        self.tech_wind_power.compute_v_e()
            
        # Wind power potential (for profile types 'annual', 'winter', and 'total', and remaining):
        self.tech_wind_power.compute_v_e_pot()

            
        """--------------------------------------------------------------------
        Biomass Potentials and Current Consumption:
        """ 
        # Wet biomass supply:
        self.supply.compute_s_h_wet_biomass()
        
        # Wood supply:
        self.supply.compute_s_h_wood()        
        self.supply.compute_s_h_wood_consumption(self.tech_wood_boiler.get_u_wd())
        
        # Biomass tech (overall):
        tmp_n = len(df_base)
        tmp_null_arr = np.array([0]*tmp_n)
        self.tech_biomass.update_v_e(tmp_null_arr)
        self.tech_biomass.update_v_e_cons(tmp_null_arr)
        self.tech_biomass.update_v_e_exp(tmp_null_arr)
        self.tech_biomass.update_v_h(tmp_null_arr)
        self.tech_biomass.update_v_h_curt(tmp_null_arr)

        """--------------------------------------------------------------------
        Hydro Potentials and Current Consumption:
        """         
        self.supply.compute_s_hydro()
            
        self.tech_hydro_power.update_v_e_pot(self.supply.get_s_hydro())
        self.tech_hydro_power.update_v_e(self.supply.get_s_hydro())

        """--------------------------------------------------------------------
        Local generation replaced by national generators:
        """
        # The existing generation of local techs that are part of a national
        # generation profile is removed (otherwise counted twice):
        if 'hydro_power' in self.national_counterparts:
            self.tech_hydro_power.update_v_e(
                np.zeros(len(self.tech_hydro_power.get_v_e()))
                )
        if 'wind_power' in self.national_counterparts:
            self.tech_wind_power.remove_existing_generation()

        """--------------------------------------------------------------------
        Electricity mix: self-consumption (cons), export (exp), import (m):
        """
        dem_eb.get_local_electricity_mix(
            self.energy_demand,
            self.tech_instances,
            export_allocation=scen_techs['electricity_export_allocation']
            )
        
        # Run test for solar PV:     
        sum_PV = (
            sum(self.tech_solar_pv_rooftop.get_v_e_cons()) 
            + sum(self.tech_solar_pv_rooftop.get_v_e_exp())
            )

        dem_eb.energy_balance_test(
            value_1=sum(self.tech_solar_pv_rooftop.get_v_e()),
            value_2=sum_PV,
            description='Solar PV'
            )
        
        """--------------------------------------------------------------------
        Grid Import:
        """
        if 'national_generation' in self.tech_instances:
            # National generation is modelled explicitly; the remaining
            # import is not split by the national electricity mix:
            self.tech_grid_supply.compute_base_grid_import_without_split()
        else:
            self.tech_grid_supply.compute_base_grid_import()
        
        if self.toggle_energy_balance_tests:
            sum_a = dem_helper.get_m_e_ch_sum(self.tech_grid_supply)
            sum_b = (
                sum(self.tech_grid_supply.get_m_e_ch())
                + sum(self.tech_grid_supply.get_m_e_cbimport())
                )        
            dem_eb.energy_balance_test(
                sum(self.tech_grid_supply.get_m_e_ch()), 
                sum_a,
                'electricity mix'
                )        
            dem_eb.energy_balance_test(
                sum(self.tech_grid_supply.get_m_e()), 
                sum_b, 
                'electricity import'
                )
            
        """--------------------------------------------------------------------
        Allocate fuel consumption:
        """
        self.__allocate_fuel_imports()



        """--------------------------------------------------------------------
        """

        #----------------------------------------------------------------------
        # Local electricity generation:
        dem_eb.get_local_electricity_mix(
            self.energy_demand,
            self.tech_instances,
            export_allocation=scen_techs['electricity_export_allocation']
            )
        
        #----------------------------------------------------------------------
        # Update df_base:        
        dem_helper.update_df_results(
            self.energy_demand,
            self.supply,
            self.building_inertia_flex,
            self.tech_instances,
            df_base
            )
        
        
        #----------------------------------------------------------------------
        # Check energy balances:
        if self.toggle_energy_balance_tests:
            dem_eb.electricity_balance_test(
                scen_techs=scen_techs,
                df_scen=df_base,
                optimisation=False,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC
                )    
            dem_eb.heat_balance_test(
                scen_techs=scen_techs,
                df_scen=df_base,
                optimisation=False,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC
                )
        
        self.df_mobility_daily_base = dem_helper.create_mobility_daily_results(
            self.energy_demand, self.supply, len(df_base))
        dict_yr = dem_helper.create_dict_yr(df_base, self.energy_demand, self.supply)
        del df_interim
        return df_base, dict_yr

    def __get_mobility_reference(self, scen_techs):
        """Cache the unscaled references shared by baseline and traffic scenario."""
        if scen_techs.get('mobility', {}).get('enabled', False) is not True:
            return None
        if not hasattr(self, '_mobility_reference'):
            self._mobility_reference = dem_mobility.read_reference_profiles(
                self.paths, self.com_nr, self.com_percent_2)
        return self._mobility_reference

    def __configure_mobility(self, scen_techs):
        """Set up baseline traffic independently of the scenario switch."""
        dem_scenarios.configure_mobility(
            self.energy_demand, scen_techs, self.supply,
            self.__get_mobility_reference(scen_techs))

    def __allocate_fuel_imports(self):
        """
        Allocate fuel imports (oil, gas, wood) to the supply instance based on
        the current fuel consumption of the decentralised boilers. Must be
        called again whenever boiler outputs change in a simulation (i.e.
        non-optimisation) run, e.g. after applying scenarios.
        """
        zeros = np.zeros(len(self.supply.get_s_wd_pot()))

        # Techs that are not deployed are not in tech_instances:
        tech_ob = self.tech_instances.get('oil_boiler')
        tech_gb = self.tech_instances.get('gas_boiler')
        tech_wb = self.tech_instances.get('wood_boiler')

        # Oil:
        # ---
        m_oil = zeros + (tech_ob.get_u_oil() if tech_ob else 0.0)

        # Gas:
        # ---
        m_gas = zeros + (tech_gb.get_u_gas() if tech_gb else 0.0)

        # Wood:
        # ----
        u_wd_wb = zeros + (tech_wb.get_u_wd() if tech_wb else 0.0)
        m_wd = self.supply.compute_s_h_wood_consumption(u_wd_wb) # Also updates consumed and remaining local wood.

        # Assign fuels to supply tech:
        # ---------------------------
        self.supply.update_m_oil(m_oil)
        self.supply.update_m_gas(m_gas)
        self.supply.update_m_wd(m_wd)

    def generate_scenario(self, scen_techs, run_optimisation=True):
        
        """
        Generate scenario based on selected technolgies starting with
        base scenario.
        
        Parameters
        ----------
            
        scen_techs : dictionary
            Dictionary containing info about technologies. 
        run_optimisation : bool
            Only relevant if the optimisation is enabled
            (scen_techs['optimisation']['enabled']). If False, the scenario
            is prepared in the same way as for an optimisation, but the
            optimisation is not run (used for the pareto front, which runs
            the optimisation of each point itself). Default: True.

        Returns
        -------
        df_scen : pandas dataframe
            Dataframe with resulting hourly values.
        dict_yr_scen : dictionary
            Dictionary with reulting annual values.
        dict_total_costs : dictionary
            Dictionary with resulting total costs split by type (e.g. monetary,
            co2) and energy carrier (e.g. heat, electricity).
            (incl. levelised cost)
        """     
        n_days = scen_techs['simulation']['number_of_days']
        ts_num = scen_techs['simulation']['number_of_days']*24 # [h] times steps (ts)
        
        # Initialise scenario with base scenario:
        if self.scenario_generated == True:
            df_scen = self.df_scen.copy()
            dict_yr_scen = self.dict_yr_scen
        else:
            df_scen = self.df_base.copy()
            dict_yr_scen = self.dict_yr_base

        # The scenario is generated on the full timeframe of the base scenario
        # (one year). Existing capacities, heat pump categories, district
        # heating categories and replacement capacities are therefore based on
        # annual peaks and totals. The timeseries are reduced to the simulated
        # number of days only afterwards, before the optimisation and the cost
        # module (see below).
        n_days_full = len(df_scen)//24
     
        #----------------------------------------------------------------------
        # Update techs from base scenario:     


        techs_not_deployed = []
        for tech_name, tech_instance in list(self.tech_instances.items()): # iterate over a copy()
            # Internal Calliope workaround, recreated below. It has no user
            # configuration key and may already exist on a repeated scenario.
            if tech_name == 'pile_of_berries':
                continue
            if scen_techs[tech_name]['deployment']:
                tech_instance.update_tech_properties(scen_techs[tech_name])
            elif scen_techs['optimisation']['enabled']:
                # Removed before the optimisation, i.e. after the manual
                # scenarios (which rely on the existing techs):
                techs_not_deployed.append(tech_name)
            elif tech_name in self.national_counterparts:
                print(f"\nNote: {tech_name} is replaced by national generation "
                      "(kept in the simulation with zero generation).")
            else:
                # Removing a tech would drop its existing generation without
                # reallocating it, violating the energy balances.
                print(f"\nNote: {tech_name} is kept in the simulation despite "
                      "deployment = False (deployment is only relevant "
                      "for optimisation).")

        if (scen_techs['district_heating']['demand_share_type']
                in ('fixed_current', 'min_current')
                and not scen_techs['optimisation']['enabled']):
            print("\nWarning: district_heating.demand_share_type "
                  f"'{scen_techs['district_heating']['demand_share_type']}' "
                  "is only used by the optimisation (disabled).")

        #----------------------------------------------------------------------
        # Add additional techs for new scenario:
        
        # PV Alpine
        if scen_techs['solar_pvalpine']['deployment'] and scen_techs['optimisation']['enabled']:      
            pvalpine_profile_readout = dem_solar_preprocessing_switzerland.obtain_com_pvalpine_profile(self.com_nr, self.paths)

            pv_alpine_profiles = [pvalpine_profile_readout[0][0]]
            pv_alpine_capex_numbers = [pvalpine_profile_readout[0][1]]

            self.tech_solar_pvalpine = dem_techs.SolarPVType(
                "pvalpine",
                pv_alpine_profiles,
                pv_alpine_capex_numbers,
                [0.0], 
                tech_dict = scen_techs['solar_pvalpine'])
            self.tech_solar_pvalpine.initialise_zero(n_days_full)
            self.tech_instances['solar_pvalpine'] = self.tech_solar_pvalpine

        # Heat demand manual flow
        if scen_techs['heat_demand_manual']['deployment']:                
            if not (scen_techs['optimisation']['enabled']
                    or scen_techs['optimisation']['pareto_monetary_co2']):
                # The manual heat demand is only supplied in the optimisation;
                # a simulation would silently ignore it. (The pareto front
                # sets 'enabled' to False while it generates the scenario.)
                raise ValueError(
                    "heat_demand_manual is only supported in optimisations "
                    "(optimisation.enabled = True). In a simulation the manual "
                    "heat demand would be ignored."
                    )
            self.tech_heat_demand_manual = dem_techs.HeatDemandManual(scen_techs['heat_demand_manual'])
            self.tech_heat_demand_manual.initialise_zero(n_days_full)
            self.tech_instances['heat_demand_manual'] = self.tech_heat_demand_manual

        # Waste heat flow
        if scen_techs['waste_heat']['deployment']:                
            self.tech_wh = dem_techs.WasteHeat(scen_techs['waste_heat'])
            self.tech_wh.initialise_finite(n_days_full)
            self.tech_instances['waste_heat'] = self.tech_wh

        # Waste heat (low temperature) flow
        if scen_techs['waste_heat_low_temperature']['deployment']:                
            self.tech_whlt = dem_techs.WasteHeatLowTemperature(scen_techs['waste_heat_low_temperature'])
            self.tech_whlt.initialise_finite(n_days_full)
            self.tech_instances['waste_heat_low_temperature'] = self.tech_whlt

        # Deep geothermal
        if scen_techs['deep_geothermal']['deployment']:                
            self.tech_dgt = dem_techs.DeepGeothermal(scen_techs['deep_geothermal'])
            self.tech_dgt.initialise_zero(n_days_full)
            self.tech_instances['deep_geothermal'] = self.tech_dgt


        # Thermal energy storage
        if scen_techs['tes']['deployment']:                
            self.tech_tes = dem_techs.ThermalEnergyStorage(scen_techs['tes'])
            self.tech_tes.initialise_zero(n_days_full)
            self.tech_instances['tes'] = self.tech_tes

        # Thermal energy storage
        if scen_techs['tes_sites']['deployment']:
            generation_function_mode = scen_techs['tes_sites']['list_generation_mode']
            params = scen_techs['tes_sites']['generation_function_parameters']

            if generation_function_mode == 'stub':
                tes_sites_list = dem_district_tes_availability_switzerland.tes_availability_script_stub(params)
            elif generation_function_mode == 'externally_controlled':
                tes_sites_list = dem_district_tes_availability_switzerland.tes_availability_script_externally_controlled(params)

            self.tech_tes_sites = dem_techs.ThermalEnergyStorageSites(scen_techs['tes_sites'], tes_sites_list)
            self.tech_tes_sites.initialise_zero(n_days_full)
            self.tech_instances['tes_sites'] = self.tech_tes_sites

        # Thermal energy storage - decentralised:
        if scen_techs['tes_decentralised']['deployment']:                
            self.tech_tes_decentralised = dem_techs.ThermalEnergyStorageDC(
                scen_techs['tes_decentralised']
                )
            self.tech_tes_decentralised.initialise_zero(n_days_full)
            self.tech_instances['tes_decentralised'] =\
                self.tech_tes_decentralised

        # Battery energy storage
        if scen_techs['bes']['deployment']:          
            self.tech_bes = dem_techs.BatteryEnergyStorage(scen_techs['bes'])
            self.tech_bes.initialise_zero(n_days_full)
            self.tech_instances['bes'] = self.tech_bes
        
        # Pile of Berries
        if True:                
            self.tech_pile_of_berries = dem_techs.PileOfBerries(scen_techs['bes'])
            self.tech_pile_of_berries.initialise_zero(n_days_full)
            self.tech_instances['pile_of_berries'] = self.tech_pile_of_berries

        # Gas tank energy storage
        if scen_techs['gtes']['deployment']:                
            self.tech_gtes = dem_techs.GasTankEnergyStorage(scen_techs['gtes'])
            self.tech_gtes.initialise_zero(n_days_full)
            self.tech_instances['gtes'] = self.tech_gtes

        # Gas tank energy storage
        if scen_techs['ws']['deployment']:                
            self.tech_ws = dem_techs.WoodStorage(scen_techs['ws'])
            self.tech_ws.initialise_zero(n_days_full)
            self.tech_instances['ws'] = self.tech_ws

        # Hydrogen energy storage
        if scen_techs['hes']['deployment']:                
            self.tech_hes = dem_techs.HydrogenEnergyStorage(scen_techs['hes'])
            self.tech_hes.initialise_zero(n_days_full)
            self.tech_instances['hes'] = self.tech_hes

        # Hydrothermal gasification (hg)
        if scen_techs['hydrothermal_gasification']['deployment']:
            self.tech_hydrothermal_gasification =\
                dem_techs.HydrothermalGasification(
                    scen_techs['hydrothermal_gasification']
                    )
            self.tech_hydrothermal_gasification.initialise_zero(n_days_full)
            self.tech_instances['hydrothermal_gasification'] =\
                self.tech_hydrothermal_gasification
        
        # Anaerobic digestion upgrade (agu):
        if scen_techs['anaerobic_digestion_upgrade']['deployment']:
            self.tech_anaerobic_digestion_upgrade =\
                dem_techs.AnaerobicDigestionUpgrade(
                    scen_techs['anaerobic_digestion_upgrade']
                    )
            self.tech_anaerobic_digestion_upgrade.initialise_zero(n_days_full)
            self.tech_instances['anaerobic_digestion_upgrade'] =\
                self.tech_anaerobic_digestion_upgrade
        
        # Anaerobic digestion upgrade hydrogen (aguh):
        if scen_techs['anaerobic_digestion_upgrade_hydrogen']['deployment']:
            self.tech_anaerobic_digestion_upgrade_hydrogen =\
                dem_techs.AnaerobicDigestionUpgradeHydrogen(
                    scen_techs['anaerobic_digestion_upgrade_hydrogen']
                    )
            self.tech_anaerobic_digestion_upgrade_hydrogen.initialise_zero(n_days_full)
            self.tech_instances['anaerobic_digestion_upgrade_hydrogen'] =\
                self.tech_anaerobic_digestion_upgrade_hydrogen
        
        # Anaerobic digestion CHP (aguc):
        if scen_techs['anaerobic_digestion_chp']['deployment']:
            self.tech_anaerobic_digestion_chp =\
                dem_techs.AnaerobicDigestionCHP(
                    scen_techs['anaerobic_digestion_chp']
                    )
            self.tech_anaerobic_digestion_chp.initialise_zero(n_days_full)
            self.tech_instances['anaerobic_digestion_chp'] =\
                self.tech_anaerobic_digestion_chp
        
        # Wood gasification upgrade (wgu):
        if scen_techs['wood_gasification_upgrade']['deployment'] :
            self.tech_wood_gasification_upgrade =\
                dem_techs.WoodGasificationUpgrade(
                    scen_techs['wood_gasification_upgrade']
                    )
            self.tech_wood_gasification_upgrade.initialise_zero(n_days_full)
            self.tech_instances['wood_gasification_upgrade'] =\
                self.tech_wood_gasification_upgrade
        
        # Wood gasification upgrade hydrogen (wguh):
        if scen_techs['wood_gasification_upgrade_hydrogen']['deployment']:
            self.tech_wood_gasification_upgrade_hydrogen =\
                dem_techs.WoodGasificationUpgradeHydrogen(
                    scen_techs['wood_gasification_upgrade_hydrogen']
                    )
            self.tech_wood_gasification_upgrade_hydrogen.initialise_zero(n_days_full)
            self.tech_instances['wood_gasification_upgrade_hydrogen'] =\
                self.tech_wood_gasification_upgrade_hydrogen
        
        # Wood gasification CHP (wguc):
        if scen_techs['wood_gasification_chp']['deployment']:
            self.tech_wood_gasification_chp =\
                dem_techs.WoodGasificationCHP(
                    scen_techs['wood_gasification_chp']
                    )
            self.tech_wood_gasification_chp.initialise_zero(n_days_full)
            self.tech_instances['wood_gasification_chp'] =\
                self.tech_wood_gasification_chp

        # Hydrogen production (hydp):            
        if scen_techs['hydrogen_production']['deployment']:
            self.tech_hydrogen_production =\
                dem_techs.HydrogenProduction(
                    scen_techs['hydrogen_production']
                    )
            self.tech_hydrogen_production.initialise_zero(n_days_full)
            self.tech_instances['hydrogen_production'] =\
                self.tech_hydrogen_production

        # Combined Heat and Power Gas Turbine:
        if scen_techs['chp_gt']['deployment']:
            self.tech_chp_gt = dem_techs.CHPGasTurbine(scen_techs['chp_gt'])
            self.tech_chp_gt.initialise_zero(n_days_full)
            self.tech_instances['chp_gt'] = self.tech_chp_gt
            
        # Gas turbine (central plant):
        if scen_techs['gas_turbine_cp']['deployment']:
            self.tech_gas_turbine_cp =\
                dem_techs.GasTurbineCP(scen_techs['gas_turbine_cp'])
            self.tech_gas_turbine_cp.initialise_zero(n_days_full)
            self.tech_instances['gas_turbine_cp'] = self.tech_gas_turbine_cp
        
        # Steam turbine:
        if scen_techs['steam_turbine']['deployment']:
            self.tech_steam_turbine =\
                dem_techs.SteamTurbine(scen_techs['steam_turbine'])
            self.tech_steam_turbine.initialise_zero(n_days_full)
            self.tech_instances['steam_turbine'] = self.tech_steam_turbine
            
        # Wood boiler (central plant):
        if scen_techs['wood_boiler_sg']['deployment']:
            self.tech_wood_boiler_sg =\
                dem_techs.WoodBoilerSG(scen_techs['wood_boiler_sg'])
            self.tech_wood_boiler_sg.initialise_zero(n_days_full)
            self.tech_instances['wood_boiler_sg'] = self.tech_wood_boiler_sg
            
        # Waste-to-energy plant:
        if scen_techs['waste_to_energy']['deployment']:
            self.tech_waste_to_energy =\
                dem_techs.WasteToEnergy(scen_techs['waste_to_energy'])
            self.tech_waste_to_energy.initialise_zero(n_days_full)
            self.tech_instances['waste_to_energy'] = self.tech_waste_to_energy
                    
        # Heat pump (central plant):
        # (parameters can be lists, one instance per list entry)
        hpcp_dicts = dem_helper.expand_list_parameters(
            scen_techs['heat_pump_cp'], 'heat_pump_cp'
            )
        for i, scen_tech_hpcp in enumerate(hpcp_dicts):
            scen_tech_hpcp_key = f'instance_{i+1}'
            if scen_tech_hpcp['deployment']:
                weather_year_ = (
                    self.simulation_year
                    if (
                        scen_techs['scenarios']['demand_side']
                        and scen_techs['demand_side']['simulation_year']['type'] == 'future'
                    )
                    else self.hist_data_year
                )
                 
                tech_heat_pump_cp_instance = dem_techs.HeatPumpCP(scen_tech_hpcp, instance_key = scen_tech_hpcp_key)
                
                tech_heat_pump_cp_instance.set_temperature_based_cop(dem_hp_cop_calculation.calculateHPCP_COP(
                    self.paths,
                    tech_heat_pump_cp_instance,
                    weather_year_,
                    self.com_nr_majority
                ))
                tech_heat_pump_cp_instance.compute_cop_timeseries(self.energy_demand._d_h_profile)
                tech_heat_pump_cp_instance.initialise_zero(n_days_full)
                self.tech_instances['heat_pump_cp_'+scen_tech_hpcp_key] = tech_heat_pump_cp_instance

        # Heat pump (central plant, from low temperature heat):
        if scen_techs['heat_pump_cp_lt']['deployment']:
            self.tech_heat_pump_cp_lt =\
                dem_techs.HeatPumpCPLT(scen_techs['heat_pump_cp_lt'])
            self.tech_heat_pump_cp_lt.initialise_zero(n_days_full)
            self.tech_instances['heat_pump_cp_lt'] = self.tech_heat_pump_cp_lt


        # Oil boiler (central plant):
        if scen_techs['oil_boiler_cp']['deployment']:
            self.tech_oil_boiler_cp =\
                dem_techs.OilBoilerCP(scen_techs['oil_boiler_cp'])
            self.tech_oil_boiler_cp.initialise_zero(n_days_full)
            self.tech_instances['oil_boiler_cp'] = self.tech_oil_boiler_cp

        # Electric heater (central plant):
        if scen_techs['electric_heater_cp']['deployment']:
            self.tech_electric_heater_cp =\
                dem_techs.ElectricHeaterCP(scen_techs['electric_heater_cp'])
            self.tech_electric_heater_cp.initialise_zero(n_days_full)
            self.tech_instances['electric_heater_cp'] = self.tech_electric_heater_cp

        # Wood boiler (central plant):
        if scen_techs['wood_boiler_cp']['deployment']:
            self.tech_wood_boiler_cp =\
                dem_techs.WoodBoilerCP(scen_techs['wood_boiler_cp'])
            self.tech_wood_boiler_cp.initialise_zero(n_days_full)
            self.tech_instances['wood_boiler_cp'] = self.tech_wood_boiler_cp

        # Gas boiler (central plant):
        if scen_techs['gas_boiler_cp']['deployment']:
            self.tech_gas_boiler_cp =\
                dem_techs.GasBoilerCP(scen_techs['gas_boiler_cp'])
            self.tech_gas_boiler_cp.initialise_zero(n_days_full)
            self.tech_instances['gas_boiler_cp'] = self.tech_gas_boiler_cp


        #----------------------------------------------------------------------
        # Create tech list from tech instances:        
        self.tech_list = list(self.tech_instances.keys())
        
        #----------------------------------------------------------------------
        # Check tech requirements:            
        if ('anaerobic_digestion_upgrade_hydrogen' in self.tech_list)|('wood_gasification_upgrade_hydrogen' in self.tech_list):
            if not('hydrogen_production' in self.tech_list):
                raise(Exception('Hydrogen is required for this tech list!'))        
        
        #----------------------------------------------------------------------
        # Independent of demand-side heat/weather scenarios. Recalculate from
        # the unscaled reference each time, never from a prior scenario's load.
        dem_scenarios.scenario_traffic_electrification(
            energy_demand=self.energy_demand,
            scen_techs=scen_techs,
            tech_instances=self.tech_instances,
            supply=self.supply,
            reference_profiles=self.__get_mobility_reference(scen_techs))
        if scen_techs.get('mobility', {}).get('enabled', False):
            dem_helper.update_df_results(
                self.energy_demand, self.supply, self.building_inertia_flex,
                self.tech_instances, df_scen)

        # Check overall energy balance:
        if self.toggle_energy_balance_tests:
            dem_eb.electricity_balance_test(
                scen_techs=scen_techs,
                df_scen=df_scen,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC
                )
    
            dem_eb.heat_balance_test(
                scen_techs=scen_techs,
                df_scen=df_scen,
                optimisation=False,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC,
                tes_sites_plotting_inf = self.tech_tes_sites.get_plotting_information() if scen_techs['tes_sites']['deployment'] else {}
                )
        
        # ---------------------------------------------------------------------
        # Update df_scen:

        dem_helper.update_df_results(
            self.energy_demand,
            self.supply,
            self.building_inertia_flex,
            self.tech_instances,
            df_scen
            )
        
        
        # Prepare cost calculation by getting already installed capacities before applying scenarios or optimization
        dem_costs.get_old_capacities(self.tech_instances) 

        """--------------------------------------------------------------------
        Apply scenarios:
        """
        run_combined_storage = (
            scen_techs['scenarios']['scenario_battery_plus_thermal_energy_storage'] == True
            )
        if run_combined_storage and scen_techs['optimisation']['enabled']:
            # Manual (simulation) storage dispatch is not used in
            # optimisations; the optimiser sizes and dispatches the storages.
            warnings.warn(
                "scenarios.scenario_battery_plus_thermal_energy_storage is a "
                "manual (simulation) scenario and is ignored in optimisations; "
                "the optimiser sizes and dispatches the storages via bes and "
                "tes_decentralised (deployment, capacity_kWh_max).",
                UserWarning,
                stacklevel=2,
                )
            run_combined_storage = False
        if run_combined_storage:
            # Safety check before any scenario runs: the combined controller
            # cannot run together with either legacy storage scenario.
            # Validate once here so optional-storage warnings are not repeated.
            dem_helper.validate_scenario_battery_plus_thermal_energy_storage(
                scen_techs
                )

        if scen_techs['scenarios']['demand_side'] == True:
            # TO DO: WRAP IN SCENARIO FUNCTION
            weather_year_ = (
                self.simulation_year
                if (
                    scen_techs['scenarios']['demand_side']
                    and scen_techs['demand_side']['simulation_year']['type'] == 'future'
                )
                else self.hist_data_year
            )
            
            # -----------------------------------------------------------------
            # Recalculate heat demand:
            # ------------------------            
            if len(self.com_percent) != 0:
                com_nrs = self.df_com_yr['GGDENR'].unique()
            else:
                com_nrs = []

            # Add column to df_com_yr with future heat demand:
            new_col, self.df_meta = self.energy_demand.add_future_demand_col(
                com_nrs = com_nrs,
                df_com_yr=self.df_com_yr,
                df_meta = self.df_meta,
                weather_year=weather_year_,
                hist_data_year=self.hist_data_year,
                yearly_heat_demand_col='space_heating_demand_estimation_kWh',
                new_header = 'd_h_s_yr_future',
                writeToMeta = True,
                distinguishByConstructionYear = True
                )
            
            #Adjust post-total-renovation heat demands to weather of the future
            new_col, self.df_meta = self.energy_demand.add_future_demand_col(
                com_nrs = com_nrs,
                df_com_yr=self.df_com_yr,
                df_meta = self.df_meta,
                # year=scen_techs['demand_side']['year'],
                weather_year=weather_year_,
                hist_data_year=self.hist_data_year,
                yearly_heat_demand_col='heat_energy_demand_renov_estimate_kWh',
                new_header = 'd_h_s_yr_renov_future',
                writeToMeta = False,
                distinguishByConstructionYear = False
                )
            
            post_renovation_sh_heat_demand_name = 'd_h_s_yr_future_renov_adjusted'
            # Do total renovation and heat generator replacement adjustments:
            self.df_meta = self.energy_demand.renovation_adjustments(
                com_nrs = com_nrs,
                df_com_yr=self.df_com_yr,
                df_meta = self.df_meta,
                year=self.simulation_year,
                total_renovation_activated= scen_techs['demand_side']['total_renovation'],
                use_constant_total_renovation_rate = scen_techs['demand_side']['use_constant_total_renovation_rate'],
                constant_total_renovation_rate = scen_techs['demand_side']['constant_total_renovation_rate'],
                renovation_scenario=scen_techs['demand_side']['renovation_scenario'], # 'renovation_low', 'renovation_high', 'renovation_base' or 'constant_rate',
                total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios =\
                      scen_techs['demand_side']['total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios'],
                total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios =\
                      scen_techs['demand_side']['total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios'],
                heat_generator_renovation = scen_techs['demand_side']['heat_generator_renovation'],
                optimisation_enabled = scen_techs['optimisation']['enabled'],
                scen_techs = scen_techs,
                data_year = C.RENOVATION_YEAR,
                new_header = post_renovation_sh_heat_demand_name
                )


            # 'd_h_s_yr_future_renov_adjusted'
            
            self.energy_demand.compute_d_h_yr(
                df_meta = self.df_meta,
                df_com = self.df_com_yr,
                spaceheating_column = post_renovation_sh_heat_demand_name
                )

            # Hourly heat demand:
            self.energy_demand.compute_d_h_hr(
                com_name=self.com_name_,
                com_nr_original=self.com_nr_majority,
                weather_year=weather_year_,
                )

            # Update district heating price categories to the new heat demands (future
            # weather, and total renovation if activated). Done with and without total
            # renovation: post_renovation_sh_heat_demand_name is the space heating column
            # used by compute_d_h_yr above (without total renovation it is a copy of
            # d_h_s_yr_future). Must come after the heat demand recompute
            # (compute_d_h_yr/compute_d_h_hr): the categories convert the annual heat
            # demands into capacities with the peak/annual ratio of the heat demand
            # profile, which must be the future one.
            self.tech_district_heating.update_district_heating_categories(
                self.df_com_yr, self.energy_demand,
                post_renovation_sh_heat_demand_name
                )
            
            # dem_hp_cop_calculation.calculateCOP_no_renov()

            # Heat pump COPs and heat totals per heat pump category. Computed
            # after the heat demand has been recomputed, so that space heating
            # and hot water are weighted with the future (renovated) profile:
            hps_existings_cops, hps_new_cops, hps_one_to_one_replacement_cops, tot_heat_existing, tot_heat_new, tot_heat_one_to_one = dem_hp_cop_calculation.calculateCOPs(
                paths=self.paths,
                df_com_yr=self.df_com_yr, 
                quality_factor_ashp_new = scen_techs['heat_pump']['quality_factor_ashp_new'], 
                quality_factor_ashp_old = scen_techs['heat_pump']['quality_factor_ashp_old'],
                quality_factor_gshp_new = scen_techs['heat_pump']['quality_factor_gshp_new'], 
                quality_factor_gshp_old = scen_techs['heat_pump']['quality_factor_gshp_old'],
                com_nr = self.com_nr_majority,
                dem_demand = self.energy_demand,
                weather_year = weather_year_,
                consider_renovation_effects=True,
                total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios =\
                   scen_techs['demand_side']['total_renovation_heat_generator_reassignment_rates_space_heating_for_manual_scenarios'],
                total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios =\
                   scen_techs['demand_side']['total_renovation_heat_generator_reassignment_rates_dhw_for_manual_scenarios'],
                optimisation_enabled = scen_techs['optimisation']['enabled'],
                )

            hps_existings_cops, hps_new_cops, hps_one_to_one_replacement_cops= dem_techs.HeatPump.select_right_cop_mode(scen_techs, 
                              hps_existings_cops, 
                              hps_new_cops, 
                              hps_one_to_one_replacement_cops)

            # The recomputed heat demand covers the full year; the COPs are
            # used with the timeseries of the simulated timeframe (the heat
            # totals of the categories remain annual values):
            ts_len = len(self.energy_demand.get_d_e())
            self.tech_heat_pump.set_cops_existing(hps_existings_cops[:ts_len])
            self.tech_heat_pump.set_cops_new(hps_new_cops[:ts_len])
            self.tech_heat_pump.set_cops_one_to_one_replacement(hps_one_to_one_replacement_cops[:ts_len])
            self.tech_heat_pump.set_tot_heats_for_cop_calculations(tot_heat_existing, tot_heat_new, tot_heat_one_to_one)

            # Allocate heating systems to demand:
            self.energy_demand.compute_d_h_hr_mix(
                df_meta = self.df_meta,
                tech_instances=self.tech_instances,
                n_days=n_days_full
                )

            # Central heat pumps with cop_mode 'from_file_adjusted_to_spf':
            # the SPF adjustment is weighted with the heat demand profile,
            # which has just been recomputed (A36):
            for hpcp_inst in dem_helper.get_heat_pump_cp_instances(self.tech_instances):
                hpcp_inst.recompute_cop_for_heat_profile(self.energy_demand._d_h_profile)


            #Save the replacement and existing rates of the heat generators in the tech instances.
            #They are applied to the peak output after all scenarios (incl. fossil_heater_retrofit),
            #see dem_costs.get_replacement_capacities.
            #With total renovation but without heat generator renovation, the replacement rates are 0
            #and the existing rates exclude the heat generators removed by total renovation (A13).
            if (scen_techs['demand_side']['heat_generator_renovation']
                    or scen_techs['demand_side']['total_renovation']):
                
                # (U.S.) CAN WE FIRST CHECK WHICH TECHS ARE SELECTED, AND ONLY ACT ON THOSE?
                
                techstoacton = {'ob': 'oil_boiler', 'gb': 'gas_boiler', 
                                'eh': 'electric_heater', 'hp': 'heat_pump', 
                                'wb': 'wood_boiler', 'dh': 'district_heating'}
                for k in techstoacton.keys():
                    self.tech_instances[techstoacton[k]].set_replacement_rates(
                        replacement_rate=scen_techs['demand_side']['heat_generator_replacement_rates']['v_h_'+k],
                        existing_rate=scen_techs['demand_side']['heat_generator_existing_rates']['v_h_'+k],
                        reference_peak=self.tech_instances[techstoacton[k]].get_output().max(),
                        )

            if scen_techs['demand_side']['heat_generator_renovation']:
                # Solar thermal (no effect on costs):
                power_up_for_replacement = scen_techs['demand_side']['heat_generator_replacement_rates']['v_h_solar']*self.tech_instances['solarthermal_rooftop'].get_v_h().max()
                self.tech_instances['solarthermal_rooftop'].set_power_up_for_replacement(power_up_for_replacement)

            
            # Electricity demand for heating (hourly and annual):
            self.energy_demand.compute_d_e_h(self.tech_instances)

            # Total electricity demand (hourly and annual):
            self.energy_demand.compute_d_e()

            # Update local electricity mix:
            dem_eb.get_local_electricity_mix(
                self.energy_demand,
                self.tech_instances,
                export_allocation=scen_techs['electricity_export_allocation'],
                with_bes=scen_techs['bes']['deployment'],
                )
            
            # Update import split:
            m_e_updated = self.tech_grid_supply.get_m_e()
            self.tech_grid_supply.update_m_e(m_e_updated)                      
            
            # -----------------------------------------------------------------
            # Update df_scen:
            dem_helper.update_df_results(
                self.energy_demand,
                self.supply,
                self.building_inertia_flex,
                self.tech_instances,
                df_scen
                )
            #------------------------------------------------------------------
            # Check overall energy balance:
            if self.toggle_energy_balance_tests:
                dem_eb.electricity_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC
                    )
                dem_eb.heat_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    optimisation=False,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC,
                    tes_sites_plotting_inf = self.tech_tes_sites.get_plotting_information() if scen_techs['tes_sites']['deployment'] else {}
                    )

        #Adjust fossil heater retrofit to renovation rate of heat generators. This is only done if 'demand_side''act_on_fossil_heater_retrofit' is True
        #This is only done if the optimization is not activation. If the optimization is activated, the replacement of heat generators is subject to optimization.
        techstoacton = {'ob': 'oil_boiler', 'gb': 'gas_boiler', 'eh': 'electric_heater'}
        techstoacton_fhrp_keys = {'ob': 'oil_boiler_replacement_factor', 'gb': 'gas_boiler_replacement_factor', 'eh': 'electric_boiler_replacement_factor'}
        # The replacement rates are only computed with heat generator renovation:
        if (scen_techs['demand_side']['act_on_fossil_heater_retrofit']
                and scen_techs['scenarios']['demand_side']
                and not scen_techs['demand_side']['heat_generator_renovation']):
            print("\nNote: act_on_fossil_heater_retrofit has no effect without "
                  "demand_side.heat_generator_renovation.")
        elif scen_techs['demand_side']['act_on_fossil_heater_retrofit']:
            if scen_techs['scenarios']['fossil_heater_retrofit'] == True:
                if scen_techs['scenarios']['demand_side'] == True:
                    if scen_techs['optimisation']['enabled'] == False:
                        for techkey in techstoacton.keys():
                            tech_inst = self.tech_instances[techstoacton[techkey]]
                            replacement_factor = scen_techs['fossil_heater_retrofit'][techstoacton_fhrp_keys[techkey]]
                            if replacement_factor < scen_techs['demand_side']['heat_generator_replacement_rates']['v_h_'+techkey]:
                                scen_techs['fossil_heater_retrofit'][techstoacton_fhrp_keys[techkey]] = float(scen_techs['demand_side']['heat_generator_replacement_rates']['v_h_'+techkey])
            else:
                if scen_techs['scenarios']['demand_side'] == True:
                    if scen_techs['optimisation']['enabled'] == False:
                        scen_techs['scenarios']['fossil_heater_retrofit'] = True
                        for techkey in techstoacton.keys():
                            tech_inst = self.tech_instances[techstoacton[techkey]]
                            replacement_factor = scen_techs['fossil_heater_retrofit'][techstoacton_fhrp_keys[techkey]]
                            scen_techs['fossil_heater_retrofit'][techstoacton_fhrp_keys[techkey]]=float(scen_techs['demand_side']['heat_generator_replacement_rates']['v_h_'+techkey])

        # With heat generator renovation, the fossil heater retrofit removes the share f of the heat
        # output of the old heaters: first the heaters at the end of their lifetime (replacement
        # rate r), then the old heaters still running (existing rate e). Relative to the reference
        # peak (after the demand side scenario): r' = max(r - f, 0), e' = max(e - max(f - r, 0), 0).
        # With total renovation only (r = 0): e' = max(e - f, 0) (A13).
        if (scen_techs['scenarios']['fossil_heater_retrofit']
                and scen_techs['scenarios']['demand_side']
                and (scen_techs['demand_side']['heat_generator_renovation']
                     or scen_techs['demand_side']['total_renovation'])):
            for techkey in techstoacton.keys():
                tech_inst = self.tech_instances[techstoacton[techkey]]
                retrofit_factor = scen_techs['fossil_heater_retrofit'][techstoacton_fhrp_keys[techkey]]
                replacement_rate = scen_techs['demand_side']['heat_generator_replacement_rates']['v_h_'+techkey]
                existing_rate = scen_techs['demand_side']['heat_generator_existing_rates']['v_h_'+techkey]
                tech_inst.set_replacement_rates(
                    replacement_rate=max(replacement_rate - retrofit_factor, 0.0),
                    existing_rate=max(existing_rate - max(retrofit_factor - replacement_rate, 0.0), 0.0),
                    reference_peak=tech_inst.get_replacement_reference_peak(),
                    )

        if scen_techs['scenarios']['fossil_heater_retrofit'] == True:
            print('\n fossil_heater_retrofit')
            # Check if required technologies are deployed:
            required_techs = [
                'oil_boiler',
                'gas_boiler',
                'heat_pump',
                'solar_pvrooftop',
                'wind_power',
                'hydro_power',
                'grid_supply'
                ]
            dem_helper.check_tech_for_scenario(
                techs=required_techs,
                scenario='fossil_heater_retrofit',
                scen_techs=scen_techs,
                replaced_techs=self.national_counterparts
                )

            # Apply scenario:
            dem_scenarios.scenario_heater_electric_to_hp(
                self.energy_demand,
                scen_techs,
                self.tech_instances
                )
            dem_scenarios.scenario_heater_oil_to_hp(
                self.energy_demand,
                scen_techs,
                self.tech_instances
                )            
            dem_scenarios.scenario_heater_gas_to_hp(
                self.energy_demand,
                scen_techs,
                self.tech_instances
                )
            
            # -----------------------------------------------------------------
            # Update df_scen:
            dem_helper.update_df_results(
                self.energy_demand,
                self.supply,
                self.building_inertia_flex,
                self.tech_instances,
                df_scen
                )
            
            #------------------------------------------------------------------
            # Check overall energy balance:
            if self.toggle_energy_balance_tests:
                dem_eb.electricity_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC
                    )
                dem_eb.heat_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    optimisation=False,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC,
                    tes_sites_plotting_inf = self.tech_tes_sites.get_plotting_information() if scen_techs['tes_sites']['deployment'] else {}
                    )
            
        if scen_techs['scenarios']['pv_integration'] == True:
            print('\n pv_integration')
            # Check if required technologies are deployed:
            required_techs = ['solar_pvrooftop', 'wind_power','grid_supply']
            dem_helper.check_tech_for_scenario(
                techs=required_techs,
                scenario='pv_integration',
                scen_techs=scen_techs,
                replaced_techs=self.national_counterparts
                )
            
            # Apply scenario:
            dem_scenarios.scenario_pv_integration(
                self.energy_demand,
                scen_techs,
                self.tech_instances
                )
                
            # -----------------------------------------------------------------
            # Update df_scen:
            dem_helper.update_df_results(
                self.energy_demand,
                self.supply,
                self.building_inertia_flex,
                self.tech_instances,
                df_scen
                )
            
            #------------------------------------------------------------------
            # Check overall energy balance:            
            if self.toggle_energy_balance_tests:
                dem_eb.electricity_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC
                    )
                dem_eb.heat_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    optimisation=False,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC,
                    tes_sites_plotting_inf = self.tech_tes_sites.get_plotting_information() if scen_techs['tes_sites']['deployment'] else {}
                    )
            
        if scen_techs['scenarios']['wind_integration'] == True:
            print('\n wind_integration')
            # Check if required technologies are deployed:
            required_techs = ['wind_power', 'grid_supply']
            dem_helper.check_tech_for_scenario(
                techs=required_techs,
                scenario='wind_integration',
                scen_techs=scen_techs,
                replaced_techs=self.national_counterparts
                )
            
            # Apply scenario:
            dem_scenarios.scenario_wind_integration(
                self.energy_demand,
                scen_techs,
                self.tech_instances
                )
                
            # -----------------------------------------------------------------
            # Update df_scen:
            dem_helper.update_df_results(
                self.energy_demand,
                self.supply,
                self.building_inertia_flex,
                self.tech_instances,
                df_scen
                )
            
            #------------------------------------------------------------------
            # Check overall energy balance:            
            if self.toggle_energy_balance_tests:
                dem_eb.electricity_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC
                    )
                dem_eb.heat_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    optimisation=False,
                    diff_accepted = C.DIFF_ACC,
                    diff_sum_accepted = C.DIFF_SUM_ACC,
                    tes_sites_plotting_inf = self.tech_tes_sites.get_plotting_information() if scen_techs['tes_sites']['deployment'] else {}
                    )


        legacy_storage_scenarios = [
            scenario for scenario in dem_scenarios.LEGACY_STORAGE_SCENARIOS
            if scen_techs['scenarios'][scenario] == True
            ]
        if legacy_storage_scenarios and scen_techs['optimisation']['enabled']:
            # Manual (simulation) storage dispatch is not used in
            # optimisations; the optimiser sizes and dispatches the storages.
            for scenario in legacy_storage_scenarios:
                tech = dem_scenarios.LEGACY_STORAGE_SCENARIOS[scenario][0]
                warnings.warn(
                    f"scenarios.{scenario} is a manual (simulation) scenario "
                    "and is ignored in optimisations; the optimiser sizes and "
                    f"dispatches the storage via {tech} (deployment, "
                    "capacity_kWh_max).",
                    UserWarning,
                    stacklevel=2,
                    )
            legacy_storage_scenarios = []
        if len(legacy_storage_scenarios) > 1:
            raise NotImplementedError(
                "The manual storage scenarios 'battery_energy_storage' and "
                "'thermal_energy_storage' cannot be activated together. To run "
                "a battery and a thermal energy storage together, deactivate "
                "both and activate "
                "scenarios.scenario_battery_plus_thermal_energy_storage "
                "(sizes and initial charges in "
                "scenario_battery_plus_thermal_energy_storage.storages)."
                )

        # The legacy single-storage scenarios run as the combined storage
        # scenario with only their storage (size and initial charge from
        # battery_/thermal_energy_storage_scenario). storage_scen_techs is a
        # copy, so the saved configuration keeps the user's settings.
        storage_scen_techs = scen_techs
        if legacy_storage_scenarios:
            legacy_storage = legacy_storage_scenarios[0]
            storage_scen_techs = dem_scenarios.legacy_storage_scenario_config(
                scen_techs,
                legacy_storage,
                self.tech_instances
                )
            print(f"\n {legacy_storage}: runs as "
                  "scenario_battery_plus_thermal_energy_storage with only "
                  f"{dem_scenarios.LEGACY_STORAGE_SCENARIOS[legacy_storage][0]}")
            run_combined_storage = True

        if run_combined_storage:
            print('\n scenario_battery_plus_thermal_energy_storage')
            # Configuration was validated at the start of Apply scenarios
            # (legacy scenarios: in legacy_storage_scenario_config).
            # Apply storage after demand changes and PV/wind integration.
            dem_scenarios.scenario_battery_plus_thermal_energy_storage(
                energy_demand=self.energy_demand,
                tech_instances=self.tech_instances,
                scen_techs=storage_scen_techs
                )

            #------------------------------------------------------------------
            # Update df_scen:
            dem_helper.update_df_results(
                self.energy_demand,
                self.supply,
                self.building_inertia_flex,
                self.tech_instances,
                df_scen
                )

            # Report completion only after dispatch and result accounting finish.
            print('\nCombined BES/TES dispatch completed.')

            #------------------------------------------------------------------
            # Check overall energy balance.
            if self.toggle_energy_balance_tests:
                dem_eb.electricity_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    optimisation=False,
                    diff_accepted=C.DIFF_ACC,
                    diff_sum_accepted=C.DIFF_SUM_ACC
                    )
                dem_eb.heat_balance_test(
                    scen_techs=scen_techs,
                    df_scen=df_scen,
                    optimisation=False,
                    diff_accepted=C.DIFF_ACC,
                    diff_sum_accepted=C.DIFF_SUM_ACC,
                    tes_sites_plotting_inf=(self.tech_tes_sites.get_plotting_information()
                                            if scen_techs['tes_sites']['deployment'] else {})
                    )


        if scen_techs['scenarios']['nuclear_phaseout'] == True:
            print('\n nuclear_phaseout')

                        
            dem_scenarios.scenario_nuclear_phaseout(
                scen_techs=scen_techs,
                tech_instances = self.tech_instances,
                df_scen=df_scen,
                )
            
            # -----------------------------------------------------------------
            # Update df_scen:
            dem_helper.update_df_results(
                self.energy_demand,
                self.supply,
                self.building_inertia_flex,
                self.tech_instances,
                df_scen
                )
        
        # Remove techs that are not deployed (optimisation only):
        for tech_name in techs_not_deployed:
            del self.tech_instances[tech_name]
            # print(f"{tech_name} was removed from scenario.\n")
        self.tech_list = list(self.tech_instances.keys())

        # Prepare cost calculation by calculating the capacities that need to be replaced based on scenarios
        # (the only call; the optimiser reads the stored results via get_replacement_caps()):
        dem_costs.get_replacement_capacities(self.tech_instances)

        #----------------------------------------------------------------------
        # Reduce the timeseries to the simulated number of days:
        # Everything that is derived from annual peaks or totals (existing
        # capacities, heat pump categories, district heating categories,
        # replacement capacities) has been determined on the full year above.
        # The optimisation, the cost module and the results only cover the
        # simulated days.
        dem_helper.reduce_timeframes(
            self.energy_demand,
            self.supply,
            self.tech_instances,
            n_days
            )
        df_scen = df_scen.iloc[:ts_num].copy()

        """--------------------------------------------------------------------
        Apply optimisation:
        """
        # Scenario prepared for an optimisation that is run by the caller:
        prepare_only = (
            scen_techs['optimisation']['enabled'] == True
            and not run_optimisation
            )
        
        if prepare_only:
            # No optimisation and no costs at this stage:
            dict_total_costs = {}
            model = 0
        
        elif scen_techs['optimisation']['enabled'] == True:
            optimiser = self.__create_optimiser(scen_techs)
            
            # dem_costs.prepare_cost_calculation(self.tech_instances)
            opt_results, model = optimiser.run_optimisation()

            # Read results, compute costs, update df_scen and check results:
            dict_total_costs, self.df_capacities =\
                self.__process_optimisation_results(
                    optimiser=optimiser,
                    opt_results=opt_results,
                    df_scen=df_scen,
                    scen_techs=scen_techs
                    )

        else:
            
            # Update fuel imports to boiler outputs after scenarios:
            self.__allocate_fuel_imports()

            # Compute costs in case no optimisation is applied:
            dict_total_costs = {}

            # District heating grid costs (capex of grid expansion and
            # maintenance) are based on the output per grid category, which
            # the optimisation takes from the hubs. In simulations, split the
            # output into the categories:
            if 'district_heating' in self.tech_instances:
                self.tech_district_heating.compute_v_h_by_categories()

            dict_total_costs = dem_costs.get_total_costs(self.tech_instances, self.supply, scen_techs["simulation"]["number_of_days"], debug=False)
            model = 0

        #----------------------------------------------------------------------
        # Update df_scen:
        dem_helper.update_df_results(
            self.energy_demand,
            self.supply,
            self.building_inertia_flex,
            self.tech_instances,
            df_scen
            )

        # Check energy balances of the final results (simulation runs without
        # scenarios are otherwise only checked before df_scen is updated):
        if self.toggle_energy_balance_tests and not scen_techs['optimisation']['enabled']:
            dem_eb.electricity_balance_test(
                scen_techs=scen_techs,
                df_scen=df_scen,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC
                )
            dem_eb.heat_balance_test(
                scen_techs=scen_techs,
                df_scen=df_scen,
                optimisation=False,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC,
                tes_sites_plotting_inf = self.tech_tes_sites.get_plotting_information() if scen_techs['tes_sites']['deployment'] else {}
                )

        #----------------------------------------------------------------------
        # CO2 emissions:
        # df_scen = dem_emissions.add_emissions_CO2(scen_techs, df_scen)          
                
        #----------------------------------------------------------------------
        # Check for negative values (optimisations: checked with the results
        # of the optimisation):
        if not prepare_only:
            self.__check_negative_values(df_scen)
        
        #----------------------------------------------------------------------            
        # Change column order of df_scen:
        arg = df_scen.columns.argsort()
        df_scen = df_scen[df_scen.columns[arg]]
        
        self.df_mobility_daily_scen = dem_helper.create_mobility_daily_results(
            self.energy_demand, self.supply, len(df_scen))
        dict_yr_scen = dem_helper.create_dict_yr(df_scen, self.energy_demand, self.supply)
        
        #----------------------------------------------------------------------        
        self.scen_techs = scen_techs
        self.df_scen = df_scen
        self.dict_yr_scen = dict_yr_scen
        self.dict_total_costs = dict_total_costs
        self.model = model
        self.scenario_generated = True
        
        print('\nDone')
       
    
    def __create_optimiser(self, scen_techs):
        """
        Steps before an optimisation run, used for a single optimisation and
        for each point of a pareto front: reset the unmet demand, set up the
        building inertia flexibility (if activated) and create the optimiser.
        The scenario must have been generated before (generate_scenario()).

        Parameters
        ----------
        scen_techs : dictionary
            Dictionary containing info about technologies.

        Returns
        -------
        optimiser : dem_calliope.CalliopeOptimiser
            Optimiser instance (optimisation not yet run).
        """
        # Reset unmet demands (must be met through scenario):
        self.energy_demand.reset_d_e_unmet()
        self.energy_demand.reset_d_h_unmet()
        
        # If activated, compute flexibility metrics:
        self.__setup_building_inertia_flex(scen_techs)
                    
        from district_energy_model import dem_calliope
        optimiser = dem_calliope.CalliopeOptimiser(
            tech_list=self.tech_list,
            tech_instances=self.tech_instances,
            energy_demand=self.energy_demand,
            supply=self.supply,
            building_inertia_flex=self.building_inertia_flex,
            com_name=self.com_name_,
            scen_techs=scen_techs,
            # opt_metrics=scen_techs['optimisation'],
            files_path = self.results_path
            )
        
        return optimiser

    def __process_optimisation_results(
            self,
            optimiser,
            opt_results,
            df_scen,
            scen_techs,
            storage_balance_tests=False
            ):
        """
        Steps after an optimisation run, used for a single optimisation and
        for each point of a pareto front: read the results, compute the costs,
        update df_scen, report unmet demand and curtailed heat, and check the
        energy balances and the unmet demand.

        Parameters
        ----------
        optimiser : dem_calliope.CalliopeOptimiser
            Optimiser instance after run_optimisation().
        opt_results : 
            Results returned by optimiser.run_optimisation().
        df_scen : pandas dataframe
            Dataframe with hourly values (updated in place).
        scen_techs : dictionary
            Dictionary containing info about technologies.
        storage_balance_tests : bool
            If True, the heat balance test also checks the balances of the
            thermal energy storages (see dem_eb.heat_balance_test()).

        Returns
        -------
        dict_total_costs : dictionary
            Total costs split by type (monetary, co2, Kostenmodul).
        df_capacities : pandas dataframe
            Optimised capacities.
        """
        dict_total_costs =\
            optimiser.get_optimal_output_df(
            opt_results=opt_results
            )
        df_capacities = optimiser.get_capacities(opt_results)
            
        dict_total_costs["Kostenmodul"] = dem_costs.get_total_costs(self.tech_instances, self.supply, scen_techs["simulation"]["number_of_days"], debug=False, optimisation=True)
            
        # -------------------------------------------------------------
        # Update df_scen:
        dem_helper.update_df_results(
            energy_demand=self.energy_demand,
            supply=self.supply,
            building_inertia_flex=self.building_inertia_flex,
            tech_instances=self.tech_instances,
            df_results=df_scen
            )

        # Unmet demand is only penalised (bigM_value) by the optimiser,
        # so it must be reported explicitly:
        for col in ['d_h_unmet', 'd_h_unmet_dhn', 'd_e_unmet']:
            unmet_kWh = df_scen[col].sum() if col in df_scen.columns else 0.0
            if unmet_kWh > C.DIFF_SUM_ACC:
                print(
                    f"\nWARNING: Optimisation result contains unmet demand "
                    f"({col}: {unmet_kWh:.1f} kWh). The demand could not "
                    "be met with the selected technologies and constraints, "
                    "or the solver returned an inaccurate solution "
                    "(check solver options, e.g. solver_option_FeasibilityTol)."
                    )

        # Heat co-produced by biomass technologies that district heating cannot take is curtailed:
        curt_kWh = df_scen['v_h_bm_curt'].sum() if 'v_h_bm_curt' in df_scen.columns else 0.0
        if curt_kWh > C.DIFF_SUM_ACC:
            print(
                f"\nWARNING: {curt_kWh:.1f} kWh of heat co-produced by biomass "
                "technologies were curtailed (v_h_bm_curt): district heating did "
                "not take all of it (district_heating.heat_sources.biomass is False, "
                "or district heating needs less heat than the biomass technologies produce)."
                )

        if self.toggle_energy_balance_tests:
            dem_eb.electricity_balance_test(
                scen_techs=scen_techs,
                df_scen=df_scen,
                optimisation=True,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC,
                nat_import_overlap_accepted =\
                    optimiser.get_national_import_overlap_accepted()
                )
            dem_eb.heat_balance_test(
                scen_techs=scen_techs,
                df_scen=df_scen,
                optimisation=storage_balance_tests,
                diff_accepted = C.DIFF_ACC,
                diff_sum_accepted = C.DIFF_SUM_ACC,
                tes_sites_plotting_inf = (
                    self
                    .tech_tes_sites
                    .get_plotting_information()
                    if scen_techs['tes_sites']['deployment'] else {}
                    )
                )
            dem_helper.unmet_demand_test(
                df_scen=df_scen,
                share_accepted=C.UNMET_SHARE_ACC
                )
            dem_helper.cost_consistency_test(
                dict_total_costs=dict_total_costs,
                rel_accepted=C.COST_CONSISTENCY_REL_ACC
                )

        return dict_total_costs, df_capacities

    def __check_negative_values(self, df_scen):
        """
        Check the hourly results for negative values (only if the energy
        balance tests are switched on).
        """
        if self.toggle_energy_balance_tests:
            exempted_columns_ = ['d_e_ev_cp_dev', 'd_e_ev_cp_dev_neg']
            for c in df_scen.columns:
                if c.startswith("sos") or c.startswith("soc"):
                    exempted_columns_.append(c)
                    
            dem_helper.positive_values_test_df(
                df_values = df_scen,
                description = 'df_scen',
                error_accepted=C.NEG_ACC,
                exempted_columns=exempted_columns_,
                relative_error_accepted=C.NEG_ACC_REL
                )

    def __setup_building_inertia_flex(self, scen_techs):
        """
        Create the building inertia flexibility (if activated) and the
        corresponding flexible heat demand limits for the optimisation.
        """
        # flex_label
        if (
            scen_techs['scenarios']['demand_side']
            and scen_techs['demand_side']['dr_flexibility_building_inertia']
            ):            
            
            self.building_inertia_flex =\
                dem_flexibility.BuildingInertiaFlexibility(
                    df_com_yr=self.df_com_yr,
                    yearly_heat_demand_col=self.yearly_heat_demand_col,
                    tech_dict = scen_techs['demand_side'],
                    )

            delta_loss_tot = self.building_inertia_flex.get_delta_loss_tot() 
            self.building_inertia_flex.set_space_heating_demand(
                self.energy_demand.get_d_h_s()
                )
            self.energy_demand.compute_d_h_flex_ll(delta_loss_tot)
            self.energy_demand.compute_d_h_flex_ul(delta_loss_tot)
            self.energy_demand.compute_d_h_s_flex_ll(delta_loss_tot)
            self.energy_demand.generate_flex_flag()
            self.energy_demand.generate_vs_drain_flag()
 
        else:
            self.building_inertia_flex = None

    def generate_pareto_monetary_co2(self, scen_techs, N_pareto):
        """
        Return the results of multiple optimisations for generating a pareto
        front based on the epsilon-constraint method. Selected weights for
        optimisation objectives are overwritten in this case.
        # A scenario must be computed prior to generating a pareto front
        # (i.e. by running the generate_scenario(...) method).

        Parameters
        ----------
        scen_techs : dictionary
            Dictionary containing info about technologies.
        df_scen : pandas dataframe
            Dataframe with resulting hourly values from previous scenario
            generation.
        N_pareto : int
            Number (N) of points on pareto front. N is used to calculate the
            intervals in the epsilon-constraint method.

        Returns
        -------
        pareto_results : list
            List of optimisation results. Each items in the list is a dict
            containing the results of one optimisation. Data in this
            dict can be accessed via the following keys:'eps_n', 'df_scen',
            'df_mobility_daily', 'dict_yr_scen', 'dict_total_costs',
            'df_capacities', 'scen_techs'
            (copy of scen_techs as used for this point), 'input_data'.

        """
        
        # Epsilon-Constraint method:
            # a. Run optimisation with monetary_w = 1.0, co2_w = 0.0 => eps_max
            # b. Run optimisation with monetary_w = 0.0, co2_w = 1.0 => eps_min
            # c. Define number of points on pareto front N_pareto (from input)
            # d. Calculate steps: eps_diff = (eps_max - eps_min)/(N_pareto-1)
            # e. Calculate epsilons: eps_n = eps_max - n*eps_diff
            # f. Run single-objective optimisation for each epsilon, with the
            #    constraint total_cost_co2 <= eps_n
        
        # Check the inputs before any optimisation is run (optimisation is
        # enabled by this method):
        dem_helper.check_pareto_inputs(
            optimisation_enabled=True,
            N_pareto=N_pareto
            )
        scen_techs['optimisation']['enabled'] = True
        
        # ======================================================================================================
        # Generate the scenario as for a single optimisation (without running
        # the optimisation) and create the optimiser for one pareto point:
        def reset_optimiser():
            # Start from the data as loaded (the demand-side scenario of the
            # previous point changed the dataframes in place):
            self.df_com_yr = self.__df_com_yr_input.copy(deep=True)
            self.df_meta = self.__df_meta_input.copy(deep=True)
            
            self.scenario_generated = False
            self.__generate_base_scenario(scen_techs)
            self.generate_scenario(scen_techs, run_optimisation=False)
            df_scen = self.df_scen            
            
            # Create optimiser instance:
            optimiser = self.__create_optimiser(scen_techs)

            return df_scen, optimiser
        
        # ======================================================================================================
        # Results of one pareto point (same steps and checks as after a single
        # optimisation):
        def get_point_results(optimiser, opt_results, df_scen):
            dict_total_costs, df_capacities =\
                self.__process_optimisation_results(
                    optimiser=optimiser,
                    opt_results=opt_results,
                    df_scen=df_scen,
                    scen_techs=scen_techs,
                    storage_balance_tests=True
                    )
            self.__check_negative_values(df_scen)
            
            point_results = {
                'df_scen':df_scen,
                'df_mobility_daily':dem_helper.create_mobility_daily_results(
                    self.energy_demand, self.supply, len(df_scen)),
                'dict_yr_scen':dem_helper.create_dict_yr(
                    df_scen, self.energy_demand, self.supply),
                'dict_total_costs':dict_total_costs,
                'df_capacities':df_capacities,
                # Copy, as scen_techs is changed for the following points
                # (e.g. objective weights):
                'scen_techs':copy.deepcopy(scen_techs),
                'input_data':self.get_input_data(),
                }
            
            return point_results
        
        # Set all objective-weights to 0:
        scen_techs['optimisation']['objective_monetary'] = 0.0
        scen_techs['optimisation']['objective_co2'] = 0.0
        scen_techs['optimisation']['objective_ess'] = 0.0
        scen_techs['optimisation']['objective_tss'] = 0.0
        
        
        df_scen, optimiser = reset_optimiser()

        # ---------------------------------------------------------------------
        # Run optimisation for co2 objective to obtain eps_min:
            
        # Update weights of pareto-objectives:
        scen_techs['optimisation']['objective_monetary'] = 0.00001 ## minimal cost to avoid investment in non-used capacity; CAREFUL: too small values (e.g. 1e-12 yields worse results, most likely due to numerical instability)
        scen_techs['optimisation']['objective_co2'] = 1.0
        
        # Run optimisation:
        opt_results, _ = optimiser.run_optimisation()
        
        # Results and checks:
        point_results = get_point_results(optimiser, opt_results, df_scen)
        
        eps_min = point_results['dict_total_costs']['co2']['total'] # [kgCO2]
                
        # Save results to dict:
        tmp_results_eps_min = {'eps_n':eps_min, **point_results} # in this case: eps_n = eps_min
        
        # ---------------------------------------------------------------------
        # Run optimisation for monetary objective to obtain eps_max:

        
        # Reset model:
        df_scen, optimiser = reset_optimiser()

            
        # Update weights of pareto-objectives:
        scen_techs['optimisation']['objective_monetary'] = 1.0
        scen_techs['optimisation']['objective_co2'] = 0.0
        
        # Run optimisation:
        opt_results, model = optimiser.run_optimisation()
        
        # Results and checks:
        point_results = get_point_results(optimiser, opt_results, df_scen)
        
        eps_max = point_results['dict_total_costs']['co2']['total'] # [kgCO2]
        
        # Save results to dict:
        tmp_results_eps_max = {'eps_n':eps_max, **point_results} # in this case: eps_n = eps_max

        
        # ---------------------------------------------------------------------
        # Compute delta-epsilon:
            
        # eps_N = scen_techs['optimisation']['N_pareto'] # input no longer taken from scen_techs
        eps_N = N_pareto
        eps_pareto_front = eps_max - eps_min
        eps_delta = eps_pareto_front / (eps_N - 1)
        
        # ---------------------------------------------------------------------
        # Initialise list to store results of each optimisation run:
        pareto_results = []
        
        # Safe results of left epsilon-boundary:
        pareto_results.append(tmp_results_eps_min)
        
        # ---------------------------------------------------------------------
        # Run optimisations with epsilon constraints in regular intervals
        # between min and max:
            
        # Run single-objective optimisation with monetary objective
        # (co2 objective is handled via epsilon-constraints):
        scen_techs['optimisation']['objective_monetary'] = 1.0
        scen_techs['optimisation']['objective_co2'] = 0.0

        for i in range(eps_N-2):
            # The first (min) and last (max) value has already been computed.
            # This loop computes the values in between (n=1 to n=N-2).
            
            df_scen, optimiser = reset_optimiser()
        
            n = i + 1
        
            eps_n = eps_min + n*eps_delta
            
            print("\n")
            print("=======================================================")
            print("=======================================================")
            print(f"Compute Pareto point {n+1}/{eps_N}")
            print(f"\nEpsilon: {eps_n}")
            
            # opt_results, _ = optimiser.model_rerun_e_constr(model, eps_n)
            opt_results, _ = optimiser.run_optimisation(
                rerun_eps=True,
                eps_n=eps_n
                )
            
            # Results and checks:
            point_results = get_point_results(optimiser, opt_results, df_scen)
            
            # Save results to dict:
            tmp_results_eps_n = {'eps_n':eps_n, **point_results} # [kgCO2]
            
            pareto_results.append(tmp_results_eps_n)
            
            del tmp_results_eps_n
        
        # Safe results of right epsilon-boundary:
        pareto_results.append(tmp_results_eps_max)
        
        self.pareto_results = pareto_results
        self.pareto_results_generated = True
        self.scenario_generated = False
        self.pareto_results_loaded = False
            
    def load_pareto_monetary_co2(self, filename):
        # Load from the configured output directory (self.results_path is a
        # newly created, empty directory for the current run):
        from pathlib import Path
        load_dir = Path(self.paths.root_dir) / self.paths.output_dir_name
        self.pareto_results = dem_helper.load_from_pickle(
            dir_path=str(load_dir),
            filename=filename
            )
        if any(dem_output.is_older_export_result(result['df_scen'])
               for result in self.pareto_results):
            warnings.warn(
                "The Pareto results were created with an older version of DEM: "
                "the local use per generator (v_e_*_cons) includes the "
                "electricity exported through the grid. The electricity bars in "
                "opt<N>_heat_electricity_yr therefore contain exported "
                "electricity. Create the Pareto front again to get the local use "
                "and export per generator."
                )
        self.pareto_results_loaded = True
        
    def save_results(self):
        
        if self.pareto_results_loaded == True:
            if self.scenario_generated == True:
                dem_output.input_to_file(self.results_path, self.list_input_data)
                dem_output.hourly_results_to_file(self.results_path, self.df_scen)
                dem_output.mobility_daily_results_to_file(
                    self.results_path, self.df_mobility_daily_scen)
                dem_output.scen_techs_to_file(self.results_path, self.scen_techs_input)
                dem_output.annual_results_to_file(self.results_path, self.dict_yr_scen)
                dem_output.total_costs_to_file(self.results_path, self.dict_total_costs)
                dem_output.flexibility_metrics_to_file(
                    self.results_path,
                    self.building_inertia_flex,
                    )
                if self.df_capacities is not None:
                    dem_output.capacities_to_file(self.results_path, self.df_capacities)

            else:
                return
        elif self.pareto_results_generated == True:
            for index, result in enumerate(self.pareto_results):
                dem_output.mobility_daily_results_to_file(
                    self.results_path, result['df_mobility_daily'],
                    filename=f'mobility_daily_results_pareto_{index}.csv')
            # Save results to pickle file:
            dem_helper.save_to_pickle(
                obj=self.pareto_results,
                dir_path=self.results_path,
                filename='pareto_results'
                )
            # Create csv file with pareto metrics:
            dem_output.pareto_metrics_to_csv(
                dir_path=self.results_path,
                pareto_results=self.pareto_results
                )
        elif self.scenario_generated == True:
            dem_output.input_to_file(self.results_path, self.list_input_data)
            dem_output.hourly_results_to_file(self.results_path, self.df_scen)
            dem_output.mobility_daily_results_to_file(
                self.results_path, self.df_mobility_daily_scen)
            dem_output.scen_techs_to_file(self.results_path, self.scen_techs_input)
            dem_output.annual_results_to_file(self.results_path, self.dict_yr_scen)
            dem_output.total_costs_to_file(self.results_path, self.dict_total_costs)
            dem_output.flexibility_metrics_to_file(
                self.results_path,
                self.building_inertia_flex,
                )
            if self.df_capacities is not None:
                dem_output.capacities_to_file(self.results_path, self.df_capacities)

        else:
            raise(Exception('No Scenario has been generated!'))
            
    def plot(self):
        if (not (self.pareto_results_generated or self.pareto_results_loaded)
                and self.scen_techs.get('mobility', {}).get('enabled', False)):
            dem_output.plot_mobility_comparison(
                self.df_base, self.df_scen, self.results_path,
                self.df_mobility_daily_base, self.df_mobility_daily_scen)
        if self.pareto_results_generated or self.pareto_results_loaded:
            pareto_results=self.pareto_results
            self.dict_yr_scen = 0.0
            self.df_scen = 0.0
        else:
            pareto_results=0
        

        if self.scen_techs['tes_sites']['deployment']:
            tes_sites_plotting_inf = self.tech_tes_sites.get_plotting_information()
        else:
            tes_sites_plotting_inf = {}


        dem_output.plot(
            pareto_results_loaded=self.pareto_results_loaded,
            scenario_generated=self.scenario_generated,
            pareto_results=pareto_results,
            pareto_results_generated=self.pareto_results_generated,
            results_path=self.results_path,
            dict_yr_scen=self.dict_yr_scen,
            df_scen=self.df_scen,   
            tes_sites_plotting_inf=tes_sites_plotting_inf,
            building_inertia_flex=self.building_inertia_flex,
            # Show hourly HP charging input for the HP-only combined scenario.
            combined_storage=self.scen_techs['scenarios'].get(
                'scenario_battery_plus_thermal_energy_storage', False),
            )
            
    def run(self,
            scen_techs,
            toggle_load_pareto_results = False, 
            # toggle_create_pareto_monetary_vs_co2 = False, 
            toggle_save_results = False, 
            toggle_plot = False,
            # N_pareto = []
            ):
        
        
        # Record the starting time
        start_time = time.time()
        
        # Needed by plot() also if results are loaded from file:
        self.scen_techs = scen_techs
        
        # Get optimisation inputs:
        opt_active = scen_techs['optimisation']['enabled']
        pareto_active = scen_techs['optimisation']['pareto_monetary_co2']
        
        if not toggle_load_pareto_results:
            dem_helper.check_grid_inputs(scen_techs)

        if toggle_load_pareto_results:
            print("\nLoading results from file ...")
            self.load_pareto_monetary_co2(filename='pareto_results')

        # elif toggle_create_pareto_monetary_vs_co2:
        elif pareto_active:
            # Raises an error if the optimisation is not enabled:
            dem_helper.check_pareto_inputs(
                optimisation_enabled=opt_active,
                N_pareto=scen_techs['optimisation']['N_pareto']
                )
            print("\nCreating pareto front: monetary vs. CO2")
            self.generate_pareto_monetary_co2(
                scen_techs=scen_techs,
                N_pareto=scen_techs['optimisation']['N_pareto']
                )

        else:
            print("\nGenerating scenario ...")
            self.generate_scenario(scen_techs)
            
        # Record the ending time
        end_time = time.time()
        
        # Calculate the elapsed time
        elapsed_time = end_time - start_time
        minutes, seconds = divmod(elapsed_time, 60)
        print(f'\nModel execution time: {int(minutes)} min {seconds:.1f} s')
            
        """--------------------------------------------------------------------
        Save results to file:
        """
        if toggle_save_results:
            self.save_results()

        """----------------------------------------------------------------------------
        Plot results:
        """
        if toggle_plot:
            print('\nPlotting results ...')
            self.plot()
        
    def hourly_results(self):
        return self.df_scen

    def mobility_daily_results(self):
        """Daily traffic fuels and equivalent distances for the current scenario."""
        return self.df_mobility_daily_scen.copy()
    
    def annual_results(self):
        return self.dict_yr_scen
    
    def total_cost(self):
        return self.dict_total_costs
        
    def get_plot_infos_RT(self):
        return dem_helper.get_plot_infos_RT()
    
    def get_input_data(self):
        return self.list_input_data
    
        
