# -*- coding: utf-8 -*-
"""
Created on Wed Nov 22 15:05:43 2023

@author: UeliSchilt
"""

"""
Coupling the DEM with the optimisation framework Calliope.

Reference: https://calliope.readthedocs.io/en/stable/user/introduction.html

"""

"""
CHANGES THAT MUST BE REVERTED EVENTUALLY:
    - In run_optimisation(...), the Calliope model instance was added to the
      return.
    - make this dynamic: subset_time in __create_model_dict(...)

"""


import re
import warnings

import pandas as pd
import numpy as np

from district_energy_model import dem_calliope_cc
from district_energy_model import dem_constants as C
from district_energy_model import dem_energy_balance
from district_energy_model import dem_solar_preprocessing_switzerland
from district_energy_model.techs.dem_tech_grid_export import (
    TECH_TARIFF_TECHS, get_tech_tariff_dem_tech
    )

# Calliope techs whose electricity production belongs to a DEM technology
# with own feed-in tariff (grid_export -> tech_tariffs): exact names, name
# prefixes ending in '_' (solar installations), or (prefix, roof size) for the
# rooftop PV installations of the roof groups with this roof-face size
# (solar_pvrooftop_installation_<group>_occupied / _unoccupied; see
# dem_solar_preprocessing_switzerland.get_roof_group_size). The export
# through the exit 'grid_export_<tech>' is limited to this production minus
# its direct export (carrier_export) in each timestep. See
# doc/grid_export_tech_tariffs.md and doc/pv_rooftop_feed_in_tariffs.pdf.
GRID_EXPORT_TECH_MATCH = {
    'solar_pvrooftop': 'solar_pvrooftop_installation_',
    'solar_pvrooftop_small': ('solar_pvrooftop_installation_', 'small'),
    'solar_pvrooftop_medium': ('solar_pvrooftop_installation_', 'medium'),
    'solar_pvrooftop_large': ('solar_pvrooftop_installation_', 'large'),
    'solar_pvalpine': 'solar_pvalpine_installation_',
    'wind_power': 'wind_power_unit',
    'hydro_power': 'hydro_power',
    'anaerobic_digestion_chp': 'anaerobic_digestion_chp',
    'wood_gasification_chp': 'wood_gasification_chp',
    'chp_gt': 'chp_gt_new',
    'gas_turbine_cp': 'gas_turbine_cp_exist',
    'steam_turbine': 'steam_turbine_exist',
    'waste_to_energy': 'waste_to_energy_exist',
    }
assert set(GRID_EXPORT_TECH_MATCH) == set(TECH_TARIFF_TECHS)

def matches_grid_export_tech(tech, calliope_tech):
    """
    True if calliope_tech belongs to the DEM technology tech (see
    GRID_EXPORT_TECH_MATCH).
    """
    match = GRID_EXPORT_TECH_MATCH[tech]
    if isinstance(match, tuple):
        prefix, roof_size = match
        found = re.fullmatch(
            re.escape(prefix) + r'(\d+)_(occupied|unoccupied)', calliope_tech
            )
        return (
            found is not None
            and dem_solar_preprocessing_switzerland.get_roof_group_size(
                int(found.group(1))
                ) == roof_size
            )
    if match.endswith('_'):
        return calliope_tech.startswith(match)
    return calliope_tech == match

def translate_solver_options(solver, gurobi_options):
    """
    Translate solver options given with Gurobi's parameter names to the
    selected solver. Options without an equivalent are dropped (other
    solvers reject unknown options or ignore them silently).
    """
    if solver == 'gurobi':
        return gurobi_options
    if solver == 'cbc':
        # 'threads' is not passed: only available in CBC builds with thread support
        names = {'MIPGap':'ratioGap', 'TimeLimit':'seconds',
                 'FeasibilityTol':'primalTolerance'}
    else:
        names = {}
    options = {names[k]:v for k, v in gurobi_options.items() if k in names}
    ignored = sorted(set(gurobi_options) - set(names))
    if ignored:
        print(f"\nNote: solver options not available for solver '{solver}' "
              f"are ignored: {ignored}")
    return options


class CalliopeOptimiser:
    
    # def __init__(self, tech_list, tech_instances, energy_demand, supply, com_name, opt_metrics, files_path):
    def __init__(
            self,
            tech_list,
            tech_instances,
            energy_demand,
            supply,
            building_inertia_flex,
            com_name,
            scen_techs,
            files_path
            ):
        """
        Optimisation based on modelling framework Calliope.
    
        Parameters
        ----------
        tech_list : list of strings
            List of deployed technologies.
        scen_techs : dictionary
            Input dictionary to DEM.
        df_scen : dataframe
            Dataframe containing hourly timeseries.
        com_name : string
            Name of community.
    
        Returns
        -------
        opt_results : xarray.core.dataset.Dataset
            Resulting timeseries from optimisation.
    
        """
        
        self.tech_list = tech_list
        self.energy_demand = energy_demand
        self.supply = supply
        self.building_inertia_flex = building_inertia_flex
        self.com_name = com_name
        self.scen_techs = scen_techs
        self.opt_metrics = scen_techs['optimisation']
        self.files_path = files_path
        
        self.energy_scaling_factor = self.scen_techs['optimisation']['calliope_energy_scaling_factor']
        self.available_area_scaling = 1 # This is NOT a physical area value!!!
        
        self.rerun_eps = False
        self.eps_n = 'inf'
        # Prescribed traffic fuels do not affect dispatch. Include their constant
        # emissions in reported objectives and in systemwide epsilon caps.
        self.fixed_mobility_co2 = supply.get_mobility_co2()
        self.unmet_demand_penalty = 0.0 # penalty for unmet demand and unused supply in the objective (set by run_optimisation())
        self.dhn_share_type = False
        self.dhn_share_val = 0.0
        
        self.custom_constraints = False
        
        # Flexibility:
        # -----------
        mobility = self.scen_techs.get('mobility', {})
        if mobility.get('enabled', False):
            self.ev_flex_flag = (mobility['ev_flexibility']
                                 and np.any(self.energy_demand.get_f_e_ev_pot_dy() > 0))
        else:
            self.ev_flex_flag = False            
            
        if (
            self.scen_techs['scenarios']['demand_side']
            and self.scen_techs['demand_side']['dr_flexibility_building_inertia']
                ):
            self.building_inertia_flex_flag = True
        else:
            self.building_inertia_flex_flag = False
        
        # Techs:
        # -----
        self.tech_list_new = []
        self.tech_list_old = []
        self.tech_list_grid_connection = []
        self.solar_locs = [] # Locations of the solar installations, in groups (rooftop, alpine)
        self.tech_list_pv = [] # PV techs per group (None: no PV in this group); same length as solar_locs
        self.tech_list_solarthermal = [] # Solar thermal techs per group (None: no solar thermal); same length as solar_locs
        
        # Unpack tech instances:
        if 'heat_pump' in self.tech_list:
            self.tech_heat_pump = tech_instances['heat_pump']
        
        if 'electric_heater' in self.tech_list:
            self.tech_electric_heater = tech_instances['electric_heater']
            
        if 'oil_boiler' in self.tech_list:
            self.tech_oil_boiler = tech_instances['oil_boiler']
        
        if 'gas_boiler' in self.tech_list:
            self.tech_gas_boiler = tech_instances['gas_boiler']
        
        if 'wood_boiler' in self.tech_list:
            self.tech_wood_boiler = tech_instances['wood_boiler']
        
        if 'district_heating' in self.tech_list:
            self.tech_district_heating = tech_instances['district_heating']
            
        if 'solarthermal_rooftop' in self.tech_list:
            self.tech_solarthermal_rooftop = tech_instances['solarthermal_rooftop']

        if 'solar_pvrooftop' in self.tech_list:
            self.tech_solar_pvrooftop = tech_instances['solar_pvrooftop']

        if 'solar_pvalpine' in self.tech_list:
            self.tech_solar_pvalpine = tech_instances['solar_pvalpine']

        if 'wind_power' in self.tech_list:
            self.tech_wind_power = tech_instances['wind_power']
        
        if 'hydro_power' in self.tech_list:
            self.tech_hydro_power = tech_instances['hydro_power']
            
        if 'biomass' in self.tech_list:
            self.tech_biomass = tech_instances['biomass']
        
        if 'grid_supply' in self.tech_list:
            self.tech_grid_supply = tech_instances['grid_supply']

        if 'grid_export' in self.tech_list:
            self.tech_grid_export = tech_instances['grid_export']

        # Technologies with own feed-in tariff that are part of the model
        # (one export tech 'grid_export_<tech>' each):
        self.grid_export_techs = []
        if 'grid_export' in self.tech_list:
            for tech in self.tech_grid_export.get_tech_tariff_techs():
                dem_tech = get_tech_tariff_dem_tech(tech)
                if dem_tech in self.tech_list:
                    self.grid_export_techs.append(tech)
                else:
                    warnings.warn(
                        f"grid_export.tech_tariffs.{tech}: {dem_tech} is not "
                        "deployed; its feed-in tariff is not used.",
                        UserWarning,
                        stacklevel=2,
                        )

        if 'national_generation' in self.tech_list:
            self.tech_national_generation = tech_instances['national_generation']

        if 'other' in self.tech_list:
            self.tech_other = tech_instances['other']

        if 'tes' in self.tech_list:
            self.tech_tes = tech_instances['tes']

        if 'tes_sites' in self.tech_list:
            self.tech_tes_sites = tech_instances['tes_sites']

        if 'tes_decentralised' in self.tech_list:
            self.tech_tes_decentralised = tech_instances['tes_decentralised']
            
        if 'bes' in self.tech_list:
            self.tech_bes = tech_instances['bes']

        if True:
            self.tech_pile_of_berries = tech_instances['pile_of_berries']

        if 'gtes' in self.tech_list:
            self.tech_gtes = tech_instances['gtes']

        if 'ws' in self.tech_list:
            self.tech_ws = tech_instances['ws']

        if 'hes' in self.tech_list:
            self.tech_hes = tech_instances['hes']

        if 'hydrothermal_gasification' in self.tech_list:
            self.tech_hydrothermal_gasification = tech_instances['hydrothermal_gasification']
    
        if 'anaerobic_digestion_upgrade' in self.tech_list:
            self.tech_anaerobic_digestion_upgrade = tech_instances['anaerobic_digestion_upgrade']
        
        if 'anaerobic_digestion_upgrade_hydrogen' in self.tech_list:
            self.tech_anaerobic_digestion_upgrade_hydrogen = tech_instances['anaerobic_digestion_upgrade_hydrogen']
        
        if 'anaerobic_digestion_chp' in self.tech_list:
            self.tech_anaerobic_digestion_chp = tech_instances['anaerobic_digestion_chp']
        
        if 'wood_gasification_upgrade' in self.tech_list:
            self.tech_wood_gasification_upgrade = tech_instances['wood_gasification_upgrade']
            
        if 'wood_gasification_upgrade_hydrogen' in self.tech_list:
            self.tech_wood_gasification_upgrade_hydrogen = tech_instances['wood_gasification_upgrade_hydrogen']
            
        if 'wood_gasification_chp' in self.tech_list:
            self.tech_wood_gasification_chp = tech_instances['wood_gasification_chp']
            
        if 'hydrogen_production' in self.tech_list:
            self.tech_hydrogen_production = tech_instances['hydrogen_production']

        if 'chp_gt' in self.tech_list:
            self.tech_chp_gt = tech_instances['chp_gt']
            
        if 'gas_turbine_cp' in self.tech_list:
            self.tech_gas_turbine_cp = tech_instances['gas_turbine_cp']
            
        if 'steam_turbine' in self.tech_list:
            self.tech_steam_turbine = tech_instances['steam_turbine']
            
        if 'wood_boiler_sg' in self.tech_list:
            self.tech_wood_boiler_sg = tech_instances['wood_boiler_sg']
        
        if 'waste_to_energy' in self.tech_list:
            self.tech_waste_to_energy = tech_instances['waste_to_energy']
            supply_dict = self.supply.supply_tech_dict
            if (
                    supply_dict['msw_price_CHFpkg'] < 0
                    and supply_dict['annual_msw_supply'] == 'inf'
                    and self.tech_waste_to_energy._kW_el_max == 'inf'
                    ):
                raise ValueError(
                    "waste_to_energy: a negative msw_price_CHFpkg (revenue) "
                    "with annual_msw_supply = 'inf' and kW_el_max = 'inf' "
                    "makes the optimisation unbounded. Set a finite "
                    "annual_msw_supply (supply.yaml) or kW_el_max."
                    )

        self.heat_pump_cp_deployed = False
        for x in self.tech_list:
            if x.startswith('heat_pump_cp_instance_'):
                if not self.heat_pump_cp_deployed:
                    self.tech_heat_pump_cp = {}
                    self.heat_pump_cp_deployed = True
                self.tech_heat_pump_cp[x] = tech_instances[x]

        if 'heat_pump_cp_lt' in self.tech_list:
            self.tech_heat_pump_cp_lt = tech_instances['heat_pump_cp_lt']

        if 'oil_boiler_cp' in self.tech_list:
            self.tech_oil_boiler_cp = tech_instances['oil_boiler_cp']

        if 'electric_heater_cp' in self.tech_list:
            self.tech_electric_heater_cp = tech_instances['electric_heater_cp']

        if 'wood_boiler_cp' in self.tech_list:
            self.tech_wood_boiler_cp = tech_instances['wood_boiler_cp']

        if 'gas_boiler_cp' in self.tech_list:
            self.tech_gas_boiler_cp = tech_instances['gas_boiler_cp']

        if 'deep_geothermal' in self.tech_list:
            self.tech_deep_geothermal = tech_instances['deep_geothermal']

        if 'heat_demand_manual' in self.tech_list:
            self.tech_heat_demand_manual = tech_instances['heat_demand_manual']

        if 'waste_heat' in self.tech_list:
            self.tech_waste_heat = tech_instances['waste_heat']
        
        if 'waste_heat_low_temperature' in self.tech_list:
            self.tech_waste_heat_low_temperature = tech_instances['waste_heat_low_temperature']



    def run_optimisation(self, rerun_eps=False, eps_n='inf'):
        """
        Generate the input dictionary used to run an optimisation model in
        Calliope. Then generate a Calliope model and run an optimisation.
        
        Steps:
            1. Create timeseries data
            2. Create input dict
            3. Generate and run model
    
        Parameters
        ----------
        n/a
    
        Returns
        -------
        opt_results : xarray.core.dataset.Dataset
            Resulting timeseries from optimisation.
            
        """

        print('------------------------------------------------------------')
        print('****OPTIMISATION****')
        
        import calliope
        
        ''' -------------------------------------------------------------------
        0. Get some parameters:
        '''
        # Update espilon constraint metrics (only used for pareto front):
        self.rerun_eps = rerun_eps
        self.eps_n = eps_n
        
        tmp_tot_share = 0.0
        
        if 'district_heating' in self.tech_list:
            self.dhn_share_type =\
                self.tech_district_heating.get_demand_share_type()
            self.dhn_share_val =\
                self.tech_district_heating.get_demand_share_val()
            self.dhn_qty = self.tech_district_heating.get_dhn_qty()
            if self.dhn_share_type in ('fixed', 'min', 'max'):
                tmp_tot_share += self.dhn_share_val
            self.tech_district_heating.check_current_demand_share_feasibility()
        else:
            self.dhn_share_type = 'free'
            self.dhn_share_val = 0
            self.dhn_qty = 0

        if ('heat_pump' in self.tech_list) and ('heat_pump_coptimeseries' in self.tech_list):
            raise ValueError("Both heat_pump and heat_pump_coptimeseries cannot be active at the same time!")

        if 'heat_pump' in self.tech_list:
            self.hp_fixed_demand_share =\
                self.tech_heat_pump.get_fixed_demand_share()
            self.hp_fixed_demand_share_val =\
                self.tech_heat_pump.get_fixed_demand_share_val()
            if self.hp_fixed_demand_share == True:
                tmp_tot_share += self.hp_fixed_demand_share_val
        else:
            self.hp_fixed_demand_share = False
            self.hp_fixed_demand_share_val = 0

        if 'electric_heater' in self.tech_list:
            self.eh_fixed_demand_share =\
                self.tech_electric_heater.get_fixed_demand_share()
            self.eh_fixed_demand_share_val =\
                self.tech_electric_heater.get_fixed_demand_share_val()
            if self.eh_fixed_demand_share == True:
                tmp_tot_share += self.eh_fixed_demand_share_val
        else:
            self.eh_fixed_demand_share = False
            self.eh_fixed_demand_share_val = 0
            
        if 'oil_boiler' in self.tech_list:
            self.ob_fixed_demand_share =\
                self.tech_oil_boiler.get_fixed_demand_share()
            self.ob_fixed_demand_share_val =\
                self.tech_oil_boiler.get_fixed_demand_share_val()
            if self.ob_fixed_demand_share == True:
                tmp_tot_share += self.ob_fixed_demand_share_val
        else:
            self.ob_fixed_demand_share = False
            self.ob_fixed_demand_share_val = 0
            
        if 'gas_boiler' in self.tech_list:
            self.gb_fixed_demand_share =\
                self.tech_gas_boiler.get_fixed_demand_share()
            self.gb_fixed_demand_share_val =\
                self.tech_gas_boiler.get_fixed_demand_share_val()
            if self.gb_fixed_demand_share == True:
                tmp_tot_share += self.gb_fixed_demand_share_val
        else:
            self.gb_fixed_demand_share = False
            self.gb_fixed_demand_share_val = 0
            
        if 'wood_boiler' in self.tech_list:
            self.wb_fixed_demand_share =\
                self.tech_wood_boiler.get_fixed_demand_share()
            self.wb_fixed_demand_share_val =\
                self.tech_wood_boiler.get_fixed_demand_share_val()
            if self.wb_fixed_demand_share == True:
                tmp_tot_share += self.wb_fixed_demand_share_val
        else:
            self.wb_fixed_demand_share = False
            self.wb_fixed_demand_share_val = 0
            
        # Check that the cummulative shares don't exceed 100%:
        if tmp_tot_share > 1.0:
            raise ValueError("Fixed demand share values cannot add up to more than 100%.")
        
        ''' -------------------------------------------------------------------
        1. Create timeseries data:
        '''
        # https://calliope.readthedocs.io/en/stable/user/building.html#reading-in-timeseries-from-pandas-dataframes
        # demand_heat = -(self.energy_demand.get_d_h())
        # demand_power = -(self.energy_demand.get_d_e_baseline())
        # demand_power = -(
        #     self.energy_demand.get_d_e_baseline()
        #     + self.energy_demand.get_d_e_ev()
        #     )
        
        # flex_label
        if self.building_inertia_flex_flag:
            demand_heat = -(self.energy_demand.get_d_h_flex_ll())
        else:
            demand_heat = -(self.energy_demand.get_d_h())
        
        demand_power_baseline = -(self.energy_demand.get_d_e_baseline())
        
        demand_power_ev = -(self.energy_demand.get_d_e_ev())
        demand_power_ev_cp = -(self.energy_demand.get_d_e_ev_cp())
        demand_power_ev_pd = -(self.energy_demand.get_d_e_ev_pd())
        demand_power_ev_pu = -(self.energy_demand.get_d_e_ev_pu())
        demand_power_ev_delta = demand_power_ev_pu - demand_power_ev_pd
        
        n_hours = len(self.energy_demand.get_d_e())
        null_array = np.array([0.0]*n_hours)
        
        # if 'solar_pv' in self.tech_list:
        #     pv_resource_old = self.tech_solar_pv.get_v_e()
        #     pv_resource_new = self.tech_solar_pv.get_v_e_pot_remain()
        #     eta_pv=self.tech_solar_pv.get_eta_overall()
        # else:
        #     pv_resource_old = null_array.copy()
        #     pv_resource_new = null_array.copy()
        #     eta_pv = 1

        if 'solar_pvrooftop' in self.tech_list:
            pv_rooftop_resources = [np.array(x) for x in self.tech_solar_pvrooftop.get_resources()]
        else:
            pv_rooftop_resources = [null_array.copy()]

        if 'solarthermal_rooftop' in self.tech_list:
            solarthermal_rooftop_resources = [np.array(x) for x in self.tech_solarthermal_rooftop.get_resources()]
        else:
            solarthermal_rooftop_resources = [null_array.copy()]

        if 'solar_pvalpine' in self.tech_list:
            pv_alpine_resources = [np.array(x)[:n_hours] for x in self.tech_solar_pvalpine.get_resources()]
        else:
            pv_alpine_resources = [null_array.copy()]     

        
        pv_rooftop_resources = [x / self.available_area_scaling for x in pv_rooftop_resources]
        pv_alpine_resources = [x / self.available_area_scaling for x in pv_alpine_resources]

        solarthermal_rooftop_resources = [x / self.available_area_scaling for x in solarthermal_rooftop_resources]
        # ---------------------------------------------------------------------
        # TEMPORARY
        # UN-COMMENT for saving resource to yaml:
        # import yaml
        
        # # Convert to list and save to YAML file
        # with open("tmp_results_for_testing/data.yaml", "w") as file:
        #     yaml.dump({"array": pv_resource_old.tolist()}, file, default_flow_style=False)
        # ---------------------------------------------------------------------

        supply_wet_biomass = self.supply.get_s_wet_bm_pot()
                
        if 'wind_power' in self.tech_list:
            wp_resource_annual = self.tech_wind_power.get_v_e_pot_annual_kWhpkW() # [kWh/kW] Generation profile type 'annual' (geared towards all year production)
            wp_resource_winter = self.tech_wind_power.get_v_e_pot_winter_kWhpkW() # [kWh/kW] Generatino profile type 'winter' (geared towards winter production)
        else:            
            wp_resource_annual = null_array.copy()
            wp_resource_winter = null_array.copy()
            
        if 'hydro_power' in self.tech_list:
            hydro_resource = self.tech_hydro_power.get_v_e()
        else:
            hydro_resource = null_array.copy()
        
        if 'waste_heat' in self.tech_list:
            waste_heat_resource = self.tech_waste_heat.get_v_h_resource()
        else:
            waste_heat_resource = np.zeros(shape=(1, n_hours))

        if 'heat_demand_manual' in self.tech_list:
            heat_demand_manual_resource = self.tech_heat_demand_manual.get_timeseries()
        else:
            heat_demand_manual_resource = null_array.copy()


        if 'grid_supply' in self.tech_list:
            grid_supply_resource_tariff_timeseries = self.tech_grid_supply.get_tariff_timeseries()
            grid_supply_resource_co2_intensity_timeseries = self.tech_grid_supply.get_co2_intensity_timeseries()
        else:
            grid_supply_resource_tariff_timeseries = null_array.copy()
            grid_supply_resource_co2_intensity_timeseries = null_array.copy()

        if 'grid_export' in self.tech_list:
            grid_export_resource_tariff_timeseries = self.tech_grid_export.get_tariff_timeseries()
            grid_export_resource_co2_intensity_timeseries = self.tech_grid_export.get_co2_intensity_timeseries()
        else:
            grid_export_resource_tariff_timeseries = null_array.copy()
            grid_export_resource_co2_intensity_timeseries = null_array.copy()


        if 'waste_heat_low_temperature' in self.tech_list:
            waste_heat_low_temperature_resource = self.tech_waste_heat_low_temperature.get_v_hlt_resource()
        else:
            waste_heat_low_temperature_resource = np.zeros(shape=(1, n_hours))

        if self.heat_pump_cp_deployed:
            heat_pump_cp_cops = {}
            for k in self.tech_heat_pump_cp.keys():
                t = self.tech_heat_pump_cp[k]
                heat_pump_cp_cops[k] = t.get_cop()
        else:
            heat_pump_cp_cops = {'null': null_array.copy()}

        if 'heat_pump' in self.tech_list:

            heat_pump_cops_existing = self.tech_heat_pump.get_cops_existing()
            heat_pump_cops_new = self.tech_heat_pump.get_cops_new()
            heat_pump_cops_one_to_one_replacement = self.tech_heat_pump.get_cops_one_to_one_replacement()
        else:
            heat_pump_cops_existing = null_array.copy()
            heat_pump_cops_new = null_array.copy()
            heat_pump_cops_one_to_one_replacement = null_array.copy()

        # Create a datetime index (required in Calliope)
        date_index = pd.date_range(
            start='2050-01-01',
            periods=len(demand_heat),
            freq='H'
            )
        # Set the datetime index to the Series:
        demand_heat = pd.Series(demand_heat, index=date_index)
        # demand_power = pd.Series(demand_power, index=date_index)
        demand_power_baseline = pd.Series(demand_power_baseline, index=date_index)
        demand_power_ev = pd.Series(demand_power_ev, index=date_index)
        demand_power_ev_cp = pd.Series(demand_power_ev_cp, index=date_index)
        demand_power_ev_pd = pd.Series(demand_power_ev_pd, index=date_index)
        demand_power_ev_pu = pd.Series(demand_power_ev_pu, index=date_index)
        demand_power_ev_delta = pd.Series(demand_power_ev_delta, index=date_index)

        # pv_resource_old = pd.Series(pv_resource_old, index=date_index)
        # pv_resource_new = pd.Series(pv_resource_new, index=date_index)

        
        
        pv_rooftop_resources = [pd.Series(x, index=date_index) for x in pv_rooftop_resources]
        pv_alpine_resources = [pd.Series(x, index=date_index) for x in pv_alpine_resources]

        solarthermal_rooftop_resources = [pd.Series(x, index=date_index) for x in solarthermal_rooftop_resources]

        # solar_th_resource_old = pd.Series(solar_th_resource_old, index=date_index)
        # solar_th_resource_new = pd.Series(solar_th_resource_new, index=date_index)

        supply_wet_biomass = pd.Series(supply_wet_biomass, index=date_index)
        wp_resource_annual = pd.Series(wp_resource_annual, index=date_index)
        wp_resource_winter = pd.Series(wp_resource_winter, index=date_index)
        hydro_resource = pd.Series(hydro_resource, index=date_index)
        heat_demand_manual_resource = pd.Series(heat_demand_manual_resource, index=date_index)
        waste_heat_resource = [pd.Series(waste_heat_resource[i], index=date_index) for i in range(len(waste_heat_resource))]
        waste_heat_low_temperature_resource = [pd.Series(waste_heat_low_temperature_resource[i], index=date_index) for i in range(len(waste_heat_low_temperature_resource))]

        grid_supply_resource_tariff_timeseries = pd.Series(grid_supply_resource_tariff_timeseries, index=date_index)
        grid_supply_resource_co2_intensity_timeseries = pd.Series(grid_supply_resource_co2_intensity_timeseries, index=date_index)
        
        grid_export_resource_tariff_timeseries = pd.Series(grid_export_resource_tariff_timeseries, index=date_index)
        grid_export_resource_co2_intensity_timeseries = pd.Series(grid_export_resource_co2_intensity_timeseries, index=date_index)


        heat_pump_cp_cops = {k: pd.Series(heat_pump_cp_cops[k], index=date_index) for k in heat_pump_cp_cops.keys()}

        heat_pump_cops_existing = pd.Series(heat_pump_cops_existing, index=date_index)
        heat_pump_cops_one_to_one_replacement = pd.Series(heat_pump_cops_one_to_one_replacement, index=date_index)
        heat_pump_cops_new = pd.Series(heat_pump_cops_new, index=date_index)

        # Convert pandas series to dataframe:
        df_demand_heat = demand_heat.to_frame('d_h')
        # df_demand_power = demand_power.to_frame('d_e_baseline')
        df_demand_power_baseline = demand_power_baseline.to_frame('d_e_baseline')
        df_demand_power_ev = demand_power_ev.to_frame('d_e_ev')
        df_demand_power_ev_cp = demand_power_ev_cp.to_frame('d_e_ev_cp')
        df_demand_power_ev_pd = demand_power_ev_pd.to_frame('d_e_ev_pd')
        df_demand_power_ev_pu = demand_power_ev_pu.to_frame('d_e_ev_pu')
        df_demand_power_ev_delta = demand_power_ev_delta.to_frame('d_e_ev_delta')

        # df_pv_resource_old = pv_resource_old.to_frame('v_e_pv')
        # df_pv_resource_new = pv_resource_new.to_frame('v_e_pv')

        # df_pv_rooftop_resource = [pv_rooftop_resources[i].to_frame('v_e_pvrooftop_'+str(i)) for i in range(len(pv_rooftop_resources))]
        df_pv_rooftop_resource = pd.concat(pv_rooftop_resources, axis = 1)
        df_pv_rooftop_resource.columns = ['v_e_pvrooftop_'+str(i) for i in range(len(pv_rooftop_resources))]

        df_pv_alpine_resource = pd.concat(pv_alpine_resources, axis = 1)
        df_pv_alpine_resource.columns = ['v_e_pvalpine_'+str(i) for i in range(len(pv_alpine_resources))]

        df_solarthermal_rooftop_resource = pd.concat(solarthermal_rooftop_resources, axis = 1)
        df_solarthermal_rooftop_resource.columns = ['v_h_solarthermalrooftop_'+str(i) for i in range(len(solarthermal_rooftop_resources))]


        # df_solar_th_resource_old = solar_th_resource_old.to_frame('v_h_solar_th')
        # df_solar_th_resource_new = solar_th_resource_new.to_frame('v_h_solar_th')

        df_supply_wet_biomass = supply_wet_biomass.to_frame('s_wet_bm')
        df_wp_resource_annual = wp_resource_annual.to_frame('v_e_wp')
        df_wp_resource_winter = wp_resource_winter.to_frame('v_e_wp')
        df_hydro_resource = hydro_resource.to_frame('v_e_hydro')
        df_heat_demand_manual_resource = - heat_demand_manual_resource.to_frame('d_h_m')
        df_waste_heat_resource = pd.DataFrame({'v_h_wh_'+str(i): waste_heat_resource[i] for i in range(len(waste_heat_resource))})
        df_waste_heat_low_temperature_resource = pd.DataFrame({'v_hlt_whlt_'+str(i): waste_heat_low_temperature_resource[i] for i in range(len(waste_heat_low_temperature_resource))})
        # df_waste_heat_low_temperature_resource = waste_heat_low_temperature_resource.to_frame('v_hlt_whlt')

        df_grid_supply_timeseries = pd.DataFrame({
                                    "tariff_timeseries": grid_supply_resource_tariff_timeseries * self.energy_scaling_factor,
                                    "co2_intensity_timeseries": grid_supply_resource_co2_intensity_timeseries * self.energy_scaling_factor
                                })
        if 'national_generation' in self.tech_list:
            df_national_generation_resource = pd.DataFrame(
                {g: self.tech_national_generation.get_v_e_pot(g)
                 for g in self.tech_national_generation.get_generators()},
                index=date_index
                )
            df_national_generation_cost = pd.DataFrame(
                {g: self.tech_national_generation.get_cost_timeseries(g)
                 for g in self.tech_national_generation.get_generators()},
                index=date_index
                )
            df_national_generation_co2 = pd.DataFrame(
                {g: self.tech_national_generation.get_co2_intensity_timeseries(g)
                 for g in self.tech_national_generation.get_generators()},
                index=date_index
                )
        
        df_grid_export_timeseries = pd.DataFrame({
                                    "tariff_timeseries": - grid_export_resource_tariff_timeseries * self.energy_scaling_factor,
                                    "co2_intensity_timeseries": - grid_export_resource_co2_intensity_timeseries * self.energy_scaling_factor
                                })

        # Feed-in tariffs of technologies with own tariff (one exit each; the
        # CO2 intensity is the same for all exits):
        for tech in self.grid_export_techs:
            df_grid_export_timeseries[f"tariff_timeseries_{tech}"] = -pd.Series(
                self.tech_grid_export.get_tech_tariff_timeseries(tech),
                index=date_index
                ) * self.energy_scaling_factor

        if len(self.grid_export_techs) > 0:
            import_tariff = (
                grid_supply_resource_tariff_timeseries.values
                if 'grid_supply' in self.tech_list else None
                )
            for msg in self.tech_grid_export.get_tariff_warnings(
                    self.grid_export_techs,
                    import_tariff,
                    storages=self.__get_storages_and_flexibilities()
                    ):
                warnings.warn(msg, UserWarning, stacklevel=2)


        df_heat_pump_cp_cops = {k : heat_pump_cp_cops[k].to_frame("cop") for k in heat_pump_cp_cops.keys()}

        df_heat_pump_cops_existing = heat_pump_cops_existing.to_frame('heat_pump_cops_existing')
        df_heat_pump_cops_new = heat_pump_cops_new.to_frame('heat_pump_cops_new')
        df_heat_pump_cops_one_to_one_replacement = heat_pump_cops_one_to_one_replacement.to_frame('heat_pump_cops_one_to_one_replacement')

        # print(df_heat_pump_cops_one_to_one_replacement)
        # exit()

        # Timeseries data for Calliope model: (Get these from df_scen!!!)
        timeseries_dataframes = {
            'demand_heat': df_demand_heat / self.energy_scaling_factor,
            # 'demand_power':df_demand_power,
            'demand_power_baseline':df_demand_power_baseline / self.energy_scaling_factor,
            'demand_power_ev':df_demand_power_ev / self.energy_scaling_factor,
            'demand_power_ev_cp':df_demand_power_ev_cp / self.energy_scaling_factor,
            'demand_power_ev_pd':df_demand_power_ev_pd / self.energy_scaling_factor,
            'demand_power_ev_pu':df_demand_power_ev_pu / self.energy_scaling_factor,
            'demand_power_ev_delta':df_demand_power_ev_delta / self.energy_scaling_factor,            

            # 'pv_resource_old':df_pv_resource_old,
            # 'pv_resource_new':df_pv_resource_new,

            'pvrooftop_resource': df_pv_rooftop_resource / self.energy_scaling_factor,
            'pvalpine_resource': df_pv_alpine_resource / self.energy_scaling_factor,

            'solarthermalrooftop_resource': df_solarthermal_rooftop_resource / self.energy_scaling_factor,

            # 'solar_th_resource_old':df_solar_th_resource_old,
            # 'solar_th_resource_new':df_solar_th_resource_new,            
            'wet_biomass_resource': df_supply_wet_biomass / self.energy_scaling_factor,
            'wp_resource_annual': df_wp_resource_annual, #/ self.energy_scaling_factor,
            'wp_resource_winter': df_wp_resource_winter, #/ self.energy_scaling_factor,
            'hydro_resource': df_hydro_resource / self.energy_scaling_factor,
            'heat_demand_manual': df_heat_demand_manual_resource / self.energy_scaling_factor,
            'waste_heat': df_waste_heat_resource / self.energy_scaling_factor,
            'waste_heat_low_temperature': df_waste_heat_low_temperature_resource / self.energy_scaling_factor,
            'grid_supply': df_grid_supply_timeseries,
            'grid_export': df_grid_export_timeseries,
            'heat_pump_cops_existing': df_heat_pump_cops_existing,
            'heat_pump_cops_new': df_heat_pump_cops_new,
            'heat_pump_cops_one_to_one_replacement': df_heat_pump_cops_one_to_one_replacement,

            }
        for k in df_heat_pump_cp_cops.keys():
            timeseries_dataframes[k] = df_heat_pump_cp_cops[k]
        
        if 'national_generation' in self.tech_list:
            timeseries_dataframes['national_generation'] =\
                df_national_generation_resource / self.energy_scaling_factor
            timeseries_dataframes['national_generation_cost'] =\
                df_national_generation_cost * self.energy_scaling_factor
            timeseries_dataframes['national_generation_co2'] =\
                df_national_generation_co2 * self.energy_scaling_factor
        
        
        # dftpv = timeseries_dataframes['pvrooftop_resource']
        # for key in timeseries_dataframes.keys():
        #     if timeseries_dataframes[key].isna().sum().sum() > 0:
        #         timeseries_dataframes[key] = timeseries_dataframes[key].fillna(0)
        
        ''' -------------------------------------------------------------------
        2. Create input dict:
        '''
        input_dict = self.__build_input_dict()
            # rerun_eps=rerun_eps,
            # eps_n=eps_n
            # )

        print("\nInput dict generated.\n")
        
        ''' -------------------------------------------------------------------
        3. Generate and run model:
        '''
        
        #----------------------------------------------------------------------
        # Load model:
        print("\nModel loading ...\n")
        model = calliope.Model(
            input_dict,
            timeseries_dataframes=timeseries_dataframes
            )
        
        print('\nModel running ...\n')
    
        #----------------------------------------------------------------------
        # Run model:
        calliope.set_log_verbosity('INFO')

        if self.scen_techs['tes_sites']['deployment']:
            self.custom_constraint_tes_sites = self.tech_tes_sites.get_custom_constraints_required()
        else:
            self.custom_constraint_tes_sites = False

        if self.custom_constraint_tes_sites:
            self.custom_constraints = True

        if (self.ev_flex_flag or self.building_inertia_flex_flag):
            self.custom_constraints = True

        if 'national_generation' in self.tech_list:
            # No-export and national-before-import constraints for national
            # generation (binary variables):
            self.custom_constraints = True

        if len(self.grid_export_techs) > 0:
            # Export of technologies with own feed-in tariff limited to their
            # generation:
            self.custom_constraints = True

        if self.custom_constraints:
            model.run(build_only = True)
        else:
            model.run()        
        # self.custom_constraints = False
        if self.custom_constraints:
            
            ts_len = len(demand_heat)
        
            if self.custom_constraint_tes_sites:

                # ts_len = len(demand_heat)

                #Custom constraints and costs for TES Sites

                model = dem_calliope_cc.tes_sites_lt_no_conversion_without_charging_constraint(model, ts_len, self.tech_tes_sites.get_sites_list())
                
                model = dem_calliope_cc.tes_sites_size_ratios_constraints(model, ts_len, self.tech_tes_sites.get_sites_list())

                model = dem_calliope_cc.tes_sites_minimum_size_constraints(model, ts_len, self.tech_tes_sites.get_sites_list(), self.energy_scaling_factor)

                model = dem_calliope_cc.tes_sites_exclusion_constraint(model, ts_len, self.tech_tes_sites.get_sites_list())

                monetary_weight = self.scen_techs['optimisation']['objective_monetary']
                if monetary_weight > 0:
                    model = dem_calliope_cc.tes_sites_minimum_size_cost(model, monetary_weight, ts_len, self.tech_tes_sites.get_sites_list(), self.energy_scaling_factor)
                
                model = dem_calliope_cc.tes_sites_charge_constraints(model, ts_len, self.tech_tes_sites.get_sites_list())

                

                
            if self.ev_flex_flag:
                # ts_len = len(demand_heat)
                n_days = int(ts_len/24.0) # assuming hourly timesteps and full days
                
                # Add custom constraints for EV flexibility:

                # print(model.backend)
                # exit()

                model = dem_calliope_cc.ev_flexibility_constraints(
                    model=model,
                    ts_len=ts_len,
                    n_days=n_days,
                    energy_demand=self.energy_demand,
                    energy_scaling_factor=self.energy_scaling_factor
                    )
            
            # flex_label
            if self.building_inertia_flex_flag:
                pass
                gcd = self.__create_group_constraints_dict()
                fixed_share_techs = gcd['constant_heat_sources']['techs']
                
                model = dem_calliope_cc.building_inertia_flex_constraints(
                    model=model,
                    ts_len=ts_len,
                    energy_demand=self.energy_demand,
                    building_inertia_flex=self.building_inertia_flex,
                    energy_scaling_factor=self.energy_scaling_factor,
                    fixed_share_techs=fixed_share_techs
                    )
            
            if 'national_generation' in self.tech_list:
                self.national_export_big_M = self.__get_national_export_big_M()
                
                model = dem_calliope_cc.national_generation_no_export_constraints(
                    model=model,
                    national_techs=self.tech_list_national,
                    v_e_nat_pot=self.tech_national_generation.get_v_e_pot_tot(),
                    big_M_export=self.national_export_big_M,
                    energy_scaling_factor=self.energy_scaling_factor
                    )
                
                (
                    self.national_import_big_M,
                    self.national_import_big_M_is_grid_cap
                    ) = self.__get_national_import_big_M()
                
                model = dem_calliope_cc.national_generation_before_import_constraints(
                    model=model,
                    national_techs=self.tech_list_national,
                    v_e_nat_pot=self.tech_national_generation.get_v_e_pot_tot(),
                    big_M_import=self.national_import_big_M,
                    energy_scaling_factor=self.energy_scaling_factor
                    )

            if len(self.grid_export_techs) > 0:
                model = dem_calliope_cc.grid_export_tech_constraints(
                    model=model,
                    export_flows=self.__get_grid_export_tech_flows(model),
                    )
 
        
        #----------------------------------------------------------------------
        # Save LP file: (prints file with human-readable mathematical formulation of the model)
        if self.opt_metrics['save_math_model']:
            print("\nPrinting .lp file (math model) ...\n")
            model.to_lp(f'{self.files_path}/mathematical_optimisation_model.lp')

        # ---------------------------------------------------------------------
        # Get results:        
        if self.custom_constraints:
            # Re-run model to implement custom constraints:
            new_model = model.backend.rerun()
            # see: https://calliope.readthedocs.io/en/stable/user/advanced_constraints.html#user-defined-custom-constraints   
            
            opt_results = new_model.results # for custom constraints
        
        else:
            opt_results = model.results

        termination = opt_results.attrs.get('termination_condition')
        if termination not in ['optimal', 'feasible']:
            hints = {
                'maxTimeLimit': "Increase solver_option_TimeLimit or solver_option_MIPGap.",
                'unbounded': "Check for negative costs of unlimited resources.",
                'infeasibleOrUnbounded': "Check for negative costs of unlimited resources and for conflicting constraints.",
                'infeasible': "Check for conflicting constraints (e.g. fixed demand shares, force_cap_max).",
                }
            raise RuntimeError(
                f"Optimisation failed (solver termination condition: {termination}). "
                "No results are available. " + hints.get(str(termination), "")
                )
        if termination == 'feasible':
            print("\nWARNING: The solver did not prove optimality (e.g. time "
                  "limit reached). Results are feasible but may not be optimal.")

        # Penalty for unmet demand and unused supply contained in the
        # objective (removed from the monetary total costs):
        self.unmet_demand_penalty = self.__get_unmet_demand_penalty(model)

        # ==========================================================
        # FOR TESTING ONLY!
        if self.opt_metrics['save_calliope_files']:
            import os
            print("\nPrinting Calliope files ...\n")
            folder_path = f'{self.files_path}/' # directory where calliope files folder will be created
            i = 0
            while i>=0:
                path = f"{folder_path}calliope_files_{i}"
                if os.path.isdir(path):
                    # folder already exists
                    i += 1
                    pass
                else:
                    if self.custom_constraints:
                        new_model.to_csv(path)
                    else:
                        model.to_csv(path)
                    i=-1
        # ==========================================================
        
        # arr = model.get_formatted_array('carrier_prod')
        
        if self.custom_constraints:
            return opt_results, new_model
        else:
            return opt_results, model        

    def __get_unmet_demand_keys(self):
        """
        Return the locations::carriers whose unmet demand is reported as
        d_e_unmet, d_h_unmet and d_h_unmet_dhn.
        """
        keys = {
            'd_e_unmet': ['X1::electricity', 'New_Techs::electricity'],
            'd_h_unmet': ['X1::heat', 'New_Techs::heat'],
            'd_h_unmet_dhn': [],
            }

        if 'heat_pump' in self.tech_list:
            keys['d_h_unmet'] += ['X1::heat_hp', 'New_Techs::heat_hp']
            # The solar locations are linked with hp_heat_line:
            keys['d_h_unmet'] += [loc+'::heat_hp' for locs in self.solar_locs for loc in locs]
            if 'wind_power' in self.tech_list:
                keys['d_h_unmet'] += ['loc_wp_annual::heat_hp', 'loc_wp_winter::heat_hp']

        if 'district_heating' in self.tech_list:
            keys['d_h_unmet_dhn'] += ['X1::heat_dh', 'X1::heat_dhimp']

        if 'tes_sites' in self.tech_list:
            for loc in self.tech_tes_sites.get_list_of_sitekeys():
                for x in loc:
                    if x.endswith("ht"):
                        keys['d_h_unmet_dhn'].append('X1::heat_'+x)

        # Heat carriers of central plants connected to district heating:
        dhn_carriers = {
            'steam_turbine': 'heat_st',
            'tes': 'heat_tes',
            'waste_to_energy': 'heat_wte',
            'heat_pump_cp_lt': 'heat_hpcplt',
            'oil_boiler_cp': 'heat_obcp',
            'electric_heater_cp': 'heat_ehcp',
            'wood_boiler_cp': 'heat_wbcp',
            'waste_heat': 'heat_wh',
            'deep_geothermal': 'heat_dgt',
            'gas_boiler_cp': 'heat_gbcp',
            }
        for tech, carrier in dhn_carriers.items():
            if tech in self.tech_list:
                keys['d_h_unmet_dhn'].append('X1::'+carrier)
        # All central heat pump instances share the carrier heat_hpcp:
        if self.heat_pump_cp_deployed:
            keys['d_h_unmet_dhn'].append('X1::heat_hpcp')

        return keys

    def __check_unmet_demand_on_internal_carriers(self, opt_results):
        """
        Raise an error if the optimiser used unmet demand on carriers that
        are not reported as unmet demand (e.g. wind power or building
        inertia carriers). This only happens if the demand cannot be met;
        the results would then not be consistent.
        """
        unmet = (
            opt_results['unmet_demand'].to_series()*self.energy_scaling_factor
            ).groupby(level=0).sum()
        reported = {
            key: col for col, keys in self.__get_unmet_demand_keys().items()
            for key in keys
            }
        internal = unmet[[k not in reported for k in unmet.index]]
        internal = internal[internal.abs() > C.MAX_VIOLATION_kWh]

        if len(internal) > 0:
            totals = {}
            for key, col in reported.items():
                if key in unmet.index:
                    totals[col] = totals.get(col, 0.0) + unmet[key]
            msg = (
                "The optimisation could not meet all demands: the solver used "
                "unmet demand on internal energy carriers ("
                + ", ".join(f"{k}: {v:.1f} kWh" for k, v in internal.items())
                + "). Unmet demand of the reported carriers: "
                + ", ".join(f"{k}: {v:.1f} kWh" for k, v in totals.items())
                + ". Check whether the selected technologies and constraints "
                "can cover the demand (e.g. grid_supply.kW_max, "
                "only_allow_existing, deployment)."
                )
            raise RuntimeError(msg)
    def get_capacities(self, opt_results):
        """
        Optimised capacities of the DEM technologies: Calliope decision
        variables energy_cap [kW] and storage_cap [kWh], summed over all
        locations and multiplied by the energy scaling factor.

        The Calliope techs of a DEM tech are assigned to existing, one-to-one
        replacement and new capacity where their names allow it:
            <tech>_old                       existing
            <tech>_one_to_one_replacement    replacement
            <tech>_new                       new
            <tech>, <tech>_exist(s)          total only (no split)
            solar installations: <..>_installation_<i>_occupied (existing),
                                 <..>_installation_<i>_unoccupied (new)
            district_heating: district_heating_hub_<i> (grid; import excluded)
            tes_sites: tes_site_<..>
        Supply and demand techs, transmission lines, hubs and helper techs
        are not included. energy_cap refers to the output of a tech (e.g. PV:
        peak of the generation profile in kW, not kWp).

        Parameters
        ----------
        opt_results : xarray
            Results from calliope optimisation.

        Returns
        -------
        df_capacities : pandas dataframe
            One row per DEM tech with Calliope capacities. Columns: tech,
            existing_kW, replacement_kW, new_kW, total_kW, storage_kWh,
            calliope_techs. Split columns are NaN if the tech is not split.
        """

        # Not part of the capacity output (same as in the cost module):
        techs_excluded = [
            'grid_supply', 'grid_export', 'national_generation',
            'pile_of_berries', 'heat_demand_manual',
            ]
        installation_prefix = {
            'solar_pvrooftop': 'solar_pvrooftop_installation_',
            'solar_pvalpine': 'solar_pvalpine_installation_',
            'solarthermal_rooftop': 'solar_solarthermalrooftop_installation_',
            }
        suffix_part = {
            '_old': 'existing',
            '_one_to_one_replacement': 'replacement',
            '_new': 'new',
            '': 'total',
            '_exist': 'total',
            '_exists': 'total',
            }

        def get_part(tech, calliope_tech):
            if tech in installation_prefix:
                if not calliope_tech.startswith(installation_prefix[tech]):
                    return None
                if calliope_tech.endswith('_unoccupied'):
                    return 'new'
                if calliope_tech.endswith('_occupied'):
                    return 'existing'
                return None
            if tech == 'district_heating':
                if re.fullmatch(r'district_heating_hub_\d+', calliope_tech):
                    return 'total'
                return None
            if tech == 'tes_sites':
                return 'total' if calliope_tech.startswith('tes_site_') else None
            for suffix, part in suffix_part.items():
                if calliope_tech == tech + suffix:
                    return part
            return None

        # Capacities per Calliope tech (index of results: '<loc>::<tech>'):
        caps = {}
        for var in ['energy_cap', 'storage_cap']:
            if var in opt_results:
                s = opt_results[var].to_series()*self.energy_scaling_factor
                caps[var] = s.groupby(lambda lt: lt.split('::', 1)[1]).sum()
            else:
                caps[var] = pd.Series(dtype=float)

        rows = []
        for tech in self.tech_list:
            if tech in techs_excluded:
                continue
            parts = {
                c: get_part(tech, c)
                for c in caps['energy_cap'].index.union(caps['storage_cap'].index)
                }
            parts = {c: p for c, p in parts.items() if p is not None}
            if not parts:
                continue

            e_cap = caps['energy_cap']
            e_parts = {c: p for c, p in parts.items() if c in e_cap.index}
            row = {'tech': tech}
            for part in ['existing', 'replacement', 'new']:
                if 'total' in e_parts.values() or not e_parts:
                    row[f'{part}_kW'] = np.nan
                else:
                    row[f'{part}_kW'] = sum(
                        e_cap[c] for c, p in e_parts.items() if p == part
                        )
            row['total_kW'] = sum(e_cap[c] for c in e_parts) if e_parts else np.nan
            s_parts = [c for c in parts if c in caps['storage_cap'].index]
            row['storage_kWh'] = (
                sum(caps['storage_cap'][c] for c in s_parts) if s_parts else np.nan
                )
            row['calliope_techs'] = ';'.join(sorted(parts))
            rows.append(row)

        df_capacities = pd.DataFrame(
            rows,
            columns=['tech', 'existing_kW', 'replacement_kW', 'new_kW',
                     'total_kW', 'storage_kWh', 'calliope_techs'],
            )

        return df_capacities

    def __get_unmet_demand_penalty(self, model):
        """
        Return the penalty for unmet demand and unused supply that Calliope
        adds to the objective (ensure_feasibility: bigM per unit of unmet
        demand and unused supply), and warn about unused supply.
        
        Unused supply (forced generation that cannot be used) is not part of
        the Calliope results, so the values are read from the solved backend
        model.

        Parameters
        ----------
        model : calliope.Model
            Calliope model after the optimisation (the model that was built
            and solved, also if custom constraints were added).

        Returns
        -------
        penalty : float
            Penalty in the units of the objective.
        """
        import pyomo.environ as po

        bm = getattr(model, '_backend_model', None)
        if bm is None or not hasattr(bm, 'unmet_demand'):
            # ensure_feasibility not active: no penalty in the objective
            return 0.0

        def weighted_sum(var):
            # Sum over loc::carrier and timesteps, weighted as in the objective:
            return sum(
                (v.value or 0.0)*po.value(bm.timestep_weights[idx[-1]])
                for idx, v in var.items()
                )

        unmet = weighted_sum(bm.unmet_demand)
        unused = weighted_sum(bm.unused_supply) # <= 0

        # Unused supply is not reported elsewhere:
        unused_kWh = -unused*self.energy_scaling_factor
        if unused_kWh > C.DIFF_SUM_ACC:
            unused_by_loc = {}
            for idx, v in bm.unused_supply.items():
                if v.value:
                    unused_by_loc[idx[0]] = (unused_by_loc.get(idx[0], 0.0)
                                             - v.value*self.energy_scaling_factor)
            locs = ", ".join(
                f"{k}: {val:.1f} kWh"
                for k, val in sorted(unused_by_loc.items(), key=lambda x: -x[1])
                if val > C.DIFF_SUM_ACC
                )
            print(
                f"\nWARNING: Optimisation result contains unused supply "
                f"({unused_kWh:.1f} kWh; {locs}). Generation that must be "
                "used could not be used or exported. It is penalised with "
                "bigM_value in the objective (not included in the monetary "
                "total costs)."
                )

        return float(po.value(bm.bigM))*(unmet - unused)

    def get_optimal_output_df(self,opt_results):
        """
        Write the results of the Calliope optimisation to a dataframe of the same
        format as df_scen.
        
        Parameters
        ----------
        opt_results : xarray
            Results from calliope optimisation.
                
        Returns
        -------
        df_scen_opt : panda dataframe
            Dataframe with resulting hourly values.
        dict_yr_scen_opt : dictionary
            Dictionary with reulting annual values.
        dict_total_costs : dictionary
            Dictionary with resulting total costs split by type (e.g. monetary,
            co2) and energy carrier (e.g. heat, electricity).
            (incl. levelised cost)
            
            
        """
        
        # ---------------------------------------------------------------------       
        n_hours = len(self.energy_demand.get_d_e())
        null_array = np.array([0.0]*n_hours)

        self.__check_unmet_demand_on_internal_carriers(opt_results)

        # -------------------------------------------------------------------------
        # Virtual storage for flexibility:
        # flex_label
        if self.building_inertia_flex_flag:
            # Lists to store the values for each virtual storage (one per activated technology)
            list_u_h_vs = []
            list_v_h_vs = []
            list_q_h_vs = []
            list_sos_vs = []
            list_E_vs = []
            
            list_u_h_vs_drain = []
            list_v_h_vs_drain = []
            list_q_h_vs_drain = []
            list_sos_vs_drain = []
            
            
            # Initialise energy flows:
            u_h_vs_tot = null_array.copy()
            v_h_vs_tot = null_array.copy()
            q_h_vs_tot = null_array.copy()
            E_vs_tot = 0.0
            
            u_h_vs_drain_tot = null_array.copy()
            v_h_vs_drain_tot = null_array.copy()
            q_h_vs_drain_tot = null_array.copy()
            
            flex_systems = self.building_inertia_flex.get_flex_systems()
            
            for key, acr in flex_systems.items():
                # key: full tech name (e.g., 'heat_pump', 'district_heating')
                # acr: acronym (e.g., 'hp', 'dh')

                u_h_vs_i_ = -opt_results['carrier_con'].loc[f'X1::virtual_storage_flex_{acr}::heat_vs_{acr}'].values * self.energy_scaling_factor
                v_h_vs_i_ = opt_results['carrier_prod'].loc[f'X1::virtual_storage_flex_{acr}::heat_vs_{acr}'].values * self.energy_scaling_factor

                u_h_vs_drain_i = -opt_results['carrier_con'].loc[f'X1::virtual_storage_drain_{acr}::heat_vs_{acr}'].values * self.energy_scaling_factor
                v_h_vs_drain_i = opt_results['carrier_prod'].loc[f'X1::virtual_storage_drain_{acr}::heat_vs_{acr}'].values * self.energy_scaling_factor
                
                # Adjust charging and discharging of virtual storage based on drain:
                u_h_vs_i = u_h_vs_i_ - v_h_vs_drain_i
                v_h_vs_i = v_h_vs_i_ - u_h_vs_drain_i
                
                q_h_vs_i = opt_results['storage'].loc[f'X1::virtual_storage_flex_{acr}'].values * self.energy_scaling_factor
                E_vs_i = float(opt_results['storage_cap'].loc[f'X1::virtual_storage_flex_{acr}'].values) * self.energy_scaling_factor
 
                q_h_vs_drain_i = opt_results['storage'].loc[f'X1::virtual_storage_drain_{acr}'].values * self.energy_scaling_factor
                E_vs_drain_i = float(opt_results['storage_cap'].loc[f'X1::virtual_storage_drain_{acr}'].values) * self.energy_scaling_factor
                
                if E_vs_i > 0:
                    sos_vs_i = q_h_vs_i / E_vs_i                    
                else:
                    sos_vs_i = q_h_vs_i*0
                    
                if E_vs_drain_i > 0:
                    sos_vs_drain_i = q_h_vs_drain_i / E_vs_drain_i                    
                else:
                    sos_vs_drain_i = q_h_vs_drain_i*0
                                        
                list_u_h_vs.append(u_h_vs_i)
                list_v_h_vs.append(v_h_vs_i)
                list_q_h_vs.append(q_h_vs_i)
                list_sos_vs.append(sos_vs_i)
                list_E_vs.append(E_vs_i)
                
                list_u_h_vs_drain.append(u_h_vs_drain_i)
                list_v_h_vs_drain.append(v_h_vs_drain_i)
                list_q_h_vs_drain.append(q_h_vs_drain_i)
                list_sos_vs_drain.append(sos_vs_drain_i)
                    
                u_h_vs_tot += u_h_vs_i
                v_h_vs_tot += v_h_vs_i                
                q_h_vs_tot += q_h_vs_i
                E_vs_tot += E_vs_i
                
                u_h_vs_drain_tot += u_h_vs_drain_i
                v_h_vs_drain_tot += v_h_vs_drain_i                
                q_h_vs_drain_tot += q_h_vs_drain_i

            self.building_inertia_flex.update_list_u_h(list_u_h_vs)
            self.building_inertia_flex.update_list_v_h(list_v_h_vs)
            self.building_inertia_flex.update_list_q_h(list_q_h_vs)            
            self.building_inertia_flex.update_list_sos(list_sos_vs)
            self.building_inertia_flex.update_list_E_vs(list_E_vs)     
            
            self.building_inertia_flex.update_list_u_h_drain(list_u_h_vs_drain)
            self.building_inertia_flex.update_list_v_h_drain(list_v_h_vs_drain)
            self.building_inertia_flex.update_list_q_h_drain(list_q_h_vs_drain)            
            self.building_inertia_flex.update_list_sos_drain(list_sos_vs_drain)
        
        # ---------------------------------------------------------------------
        # Extract hourly values as numpy arrays:
        
        # ! CHECK NEGATIVE / POSITIVE !!!
        # ! HOW IS ADDITIONAL ELECTRICITY DEMAND HANDLED? !!!
        # ! WHAT IF TECH IS DEACTIVATED?
        
        # -------------------
        # Heat pump:
        if 'heat_pump' in self.tech_list:                    
            v_h_hp_old = opt_results['carrier_prod'].loc['X1::heat_pump_old::heat_hp'].values * self.energy_scaling_factor
            v_h_hp_one_to_one_replacement = opt_results['carrier_prod'].loc['X1::heat_pump_one_to_one_replacement::heat_hp'].values * self.energy_scaling_factor
            v_h_hp_new = opt_results['carrier_prod'].loc['New_Techs::heat_pump_new::heat_hp'].values * self.energy_scaling_factor
           
            u_e_hp_old = -opt_results['carrier_con'].loc['X1::heat_pump_old::electricity'].values * self.energy_scaling_factor
            u_e_hp_one_to_one_replacement = -opt_results['carrier_con'].loc['X1::heat_pump_one_to_one_replacement::electricity'].values * self.energy_scaling_factor
            u_e_hp_new = -opt_results['carrier_con'].loc['New_Techs::heat_pump_new::electricity'].values * self.energy_scaling_factor

            v_h_hp = v_h_hp_old + v_h_hp_one_to_one_replacement + v_h_hp_new
            u_e_hp = u_e_hp_old + u_e_hp_one_to_one_replacement + u_e_hp_new
            u_h_hp = v_h_hp - u_e_hp

            self.tech_heat_pump.update_v_h_u_h_u_e(v_h_hp, u_h_hp, u_e_hp)

        else:            
            u_e_hp = null_array.copy()
            u_h_hp = null_array.copy()
            v_h_hp = null_array.copy()
        

        # -------------------
        # Electric heater:
        if 'electric_heater' in self.tech_list:
            v_h_eh = opt_results['carrier_prod'].loc['X1::electric_heater_old::heat'].values * self.energy_scaling_factor               
            self.tech_electric_heater.update_v_h(v_h_eh)
            u_e_eh = self.tech_electric_heater.get_u_e()
        else:
            u_e_eh = null_array.copy()

        # -------------------
        # Oil boiler:
        if 'oil_boiler' in self.tech_list:
            v_h_ob = (
                opt_results['carrier_prod'].loc['X1::oil_boiler_old::heat'].values * self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['New_Techs::oil_boiler_new::heat'].values * self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['X1::oil_boiler_one_to_one_replacement::heat'].values * self.energy_scaling_factor
                )
            self.tech_oil_boiler.update_v_h(v_h_ob)
        
        # -------------------
        # Gas boiler:
        if 'gas_boiler' in self.tech_list:
            v_h_gb = (
                opt_results['carrier_prod'].loc['X1::gas_boiler_old::heat'].values * self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['New_Techs::gas_boiler_new::heat'].values * self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['X1::gas_boiler_one_to_one_replacement::heat'].values * self.energy_scaling_factor
                )
            self.tech_gas_boiler.update_v_h(v_h_gb)

        # -------------------
        # Wood boiler:
        if 'wood_boiler' in self.tech_list:
            v_h_wb = (
                opt_results['carrier_prod'].loc['X1::wood_boiler_old::heat'].values * self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['New_Techs::wood_boiler_new::heat'].values * self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['X1::wood_boiler_one_to_one_replacement::heat'].values * self.energy_scaling_factor
                )
            self.tech_wood_boiler.update_v_h(v_h_wb)

        # -------------------
        # District heating:
        if 'district_heating' in self.tech_list:
            
            # =================================================================

            v_h_dh = opt_results['carrier_prod'].loc['X1::district_heating_hub_0::heat'].values * self.energy_scaling_factor
            for i in range(self.tech_district_heating.dhn_qty -1):
                v_h_dh += opt_results['carrier_prod'].loc['X1::district_heating_hub_'+str(i+1)+'::heat'].values * self.energy_scaling_factor
            
            for i in range(self.tech_district_heating.dhn_qty):
                v_h_of_category = opt_results['carrier_prod'].loc['X1::district_heating_hub_'+str(i)+'::heat'].values * self.energy_scaling_factor
                self.tech_district_heating.update_v_h_by_categories(v_h_of_category)
            # =================================================================
            
            self.tech_district_heating.update_v_h(v_h_dh)

            m_h_dh = opt_results['carrier_prod'].loc['X1::district_heating_import::heat_dhimp'].values * self.energy_scaling_factor
            self.tech_district_heating.update_m_h(m_h_dh)

        # -------------------
        # Solar thermal:
        if 'solar_thermal' in self.tech_list:
            v_h_solar =\
                (
                    opt_results['carrier_prod'].loc['New_Techs::solar_thermal_new::heat'].values * self.energy_scaling_factor
                    + opt_results['carrier_prod'].loc['Old_Solar_Thermal::solar_thermal_old::heat'].values * self.energy_scaling_factor
                    
                    )
            self.tech_solar_thermal.update_v_h(v_h_solar)
                
        # -------------------
        # Other (unknown) sources:
        if 'other' in self.tech_list:
            v_h_other = null_array.copy()
            self.tech_other.update_v_h(v_h_other) # !!! CURRENTLY LEAVE AS IS. MUST LATER BE HANDLED DIFFERENTLY !!!

        # -------------------
        # Solar PV:
        # if 'solar_pv' in self.tech_list:
        #     if self.tech_solar_pv.get_only_use_installed():
        #         v_e_pv =\
        #             opt_results['carrier_prod'].loc['Old_Solar_PV::solar_pv_old::electricity'].values
        #         v_e_pv_cons = (
        #             v_e_pv
        #             -opt_results['carrier_export'].loc['Old_Solar_PV::solar_pv_old::electricity'].values
        #             )
        #         v_e_pv_exp =\
        #             opt_results['carrier_export'].loc['Old_Solar_PV::solar_pv_old::electricity'].values
                
        #     else:
        #         v_e_pv = (
        #             opt_results['carrier_prod'].loc['New_Techs::solar_pv_new::electricity'].values +
        #             opt_results['carrier_prod'].loc['Old_Solar_PV::solar_pv_old::electricity'].values
        #             )
        #         v_e_pv_cons = (
        #             v_e_pv
        #             -opt_results['carrier_export'].loc['New_Techs::solar_pv_new::electricity'].values
        #             -opt_results['carrier_export'].loc['Old_Solar_PV::solar_pv_old::electricity'].values
        #             )
        #         v_e_pv_exp = (
        #             opt_results['carrier_export'].loc['New_Techs::solar_pv_new::electricity'].values + 
        #             opt_results['carrier_export'].loc['Old_Solar_PV::solar_pv_old::electricity'].values
        #             )
        #     if 'solar_thermal' in self.tech_list:
        #         self.tech_solar_pv.update_v_e(
        #                 v_e_updated=v_e_pv,
        #                 tech_solar_thermal=self.tech_solar_thermal,
        #                 consider_solar_thermal=True
        #                 )
        #     else:
        #         self.tech_solar_pv.update_v_e(
        #                 v_e_updated=v_e_pv,
        #                 consider_solar_thermal=False
        #                 )
                
        #     self.tech_solar_pv.update_v_e_cons(v_e_pv_cons)
        #     self.tech_solar_pv.update_v_e_exp(v_e_pv_exp)


        # -------------------
        # Solar PV rooftop:
        if 'solar_pvrooftop' in self.tech_list:

            pvrooftop_cats = self.tech_solar_pvrooftop.get_num_installations()

            if self.tech_solar_pvrooftop.get_only_use_installed():

                v_e_pvrooftop_s = [self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           for i in range(pvrooftop_cats)]

                v_e_pvrooftop_s_cons = [v_e_pvrooftop_s[i] - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           for i in range(pvrooftop_cats)]

                v_e_pvrooftop_s_exp = [self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           for i in range(pvrooftop_cats)]
                
            else:

                v_e_pvrooftop_s = [self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           + self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_unoccupied'+'::electricity'].values
                           for i in range(pvrooftop_cats)]

                v_e_pvrooftop_s_cons = [v_e_pvrooftop_s[i] - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_occupied'+'::electricity'].values 
                                - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_unoccupied'+'::electricity'].values 
                           for i in range(pvrooftop_cats)]

                v_e_pvrooftop_s_exp = [self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_occupied'+'::electricity'].values 
                               + self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_pvrooftop_installation_'+str(i)+'_unoccupied'+'::electricity'].values
                           for i in range(pvrooftop_cats)]
            
            self.tech_solar_pvrooftop.update_v_e(v_e_pvrooftop_s)
            self.tech_solar_pvrooftop.update_v_e_cons(v_e_pvrooftop_s_cons)
            self.tech_solar_pvrooftop.update_v_e_exp(v_e_pvrooftop_s_exp)

        if 'solarthermal_rooftop' in self.tech_list:

            solarthermal_rooftop_cats = self.tech_solarthermal_rooftop.get_num_installations()

            # if self.tech_solarthermal_rooftop.get_only_use_installed():

                # v_h_solarthermalrooftop_s = [opt_results['carrier_prod'].loc['solarthermal_rooftop_installation_'+str(i)+'::solarthermal_rooftop_installation_'+str(i)+'_occupied'+'::heat_hp'].values 
                #            for i in range(solarthermal_rooftop_cats)]

                # v_h_solarthermalrooftop_s_cons = [v_h_pvrooftop_s[i] - opt_results['carrier_export'].loc['solarthermal_rooftop_installation_'+str(i)+'::solarthermal_rooftop_installation_'+str(i)+'_occupied'+'::heat_hp'].values 
                #            for i in range(solarthermal_rooftop_cats)]

                # v_h_solarthermalrooftop_s_exp = [opt_results['carrier_export'].loc['solarthermal_rooftop_installation_'+str(i)+'::solarthermal_rooftop_installation_'+str(i)+'_occupied'+'::heat_hp'].values 
                #            for i in range(solarthermal_rooftop_cats)]
                
            # else:
            if True:

                # print(opt_results['carrier_prod']['loc_tech_carriers_prod'])
                # print(type(opt_results['carrier_prod']))
                # exit()

                v_h_solarthermalrooftop_s = [self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_solarthermalrooftop_installation_'+str(i)+'_occupied'+'::heat_hp'].values 
                           + self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_solarthermalrooftop_installation_'+str(i)+'_unoccupied'+'::heat_hp'].values
                           for i in range(solarthermal_rooftop_cats)]

                v_h_solarthermalrooftop_s_cons = [v_h_solarthermalrooftop_s[i] - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_solarthermalrooftop_installation_'+str(i)+'_occupied'+'::heat_hp'].values 
                                - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_solarthermalrooftop_installation_'+str(i)+'_unoccupied'+'::heat_hp'].values 
                           for i in range(solarthermal_rooftop_cats)]

                v_h_solarthermalrooftop_s_exp = [self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_solarthermalrooftop_installation_'+str(i)+'_occupied'+'::heat_hp'].values 
                               + self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvrooftop_installation_'+str(i)+'::solar_solarthermalrooftop_installation_'+str(i)+'_unoccupied'+'::heat_hp'].values
                           for i in range(solarthermal_rooftop_cats)]
            
            self.tech_solarthermal_rooftop.update_v_h(v_h_solarthermalrooftop_s)
            self.tech_solarthermal_rooftop.update_v_h_cons(v_h_solarthermalrooftop_s_cons)
            self.tech_solarthermal_rooftop.update_v_h_exp(v_h_solarthermalrooftop_s_exp)   

        else:
            ...

            # self.tech_solarthermal_rooftop.update_v_h(null_array.copy())
            # self.tech_solarthermal_rooftop.update_v_h_cons(null_array.copy())
            # self.tech_solarthermal_rooftop.update_v_h_exp(null_array.copy())   

            # raise Exception("Not implemented")

        #ALPINE PV 

        if 'solar_pvalpine' in self.tech_list:

            pvalpine_cats = self.tech_solar_pvalpine.get_num_installations()

            # print(opt_results['carrier_prod'].coords)
            # print(opt_results['carrier_prod'].coords["loc_tech_carriers_prod"])
            # print(opt_results['carrier_prod'].coords["loc_tech_carriers_prod"].to_index().names)
            # print(opt_results['carrier_prod']['loc_tech_carriers_prod'])

            # exit()

            if self.tech_solar_pvalpine.get_only_use_installed():

                v_e_pvalpine_s = [self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           for i in range(pvalpine_cats)]

                v_e_pvalpine_s_cons = [v_e_pvalpine_s[i] - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           for i in range(pvalpine_cats)]

                v_e_pvalpine_s_exp = [self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           for i in range(pvalpine_cats)]
                
            else:

                v_e_pvalpine_s = [self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_occupied'+'::electricity'].values 
                           + self.energy_scaling_factor*opt_results['carrier_prod'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_unoccupied'+'::electricity'].values
                           for i in range(pvalpine_cats)]

                v_e_pvalpine_s_cons = [v_e_pvalpine_s[i] - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_occupied'+'::electricity'].values 
                                - self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_unoccupied'+'::electricity'].values 
                           for i in range(pvalpine_cats)]

                v_e_pvalpine_s_exp = [self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_occupied'+'::electricity'].values 
                               + self.energy_scaling_factor*opt_results['carrier_export'].loc['solar_pvalpine_installation_'+str(i)+'::solar_pvalpine_installation_'+str(i)+'_unoccupied'+'::electricity'].values
                           for i in range(pvalpine_cats)]
            
            self.tech_solar_pvalpine.update_v_e(v_e_pvalpine_s)
            self.tech_solar_pvalpine.update_v_e_cons(v_e_pvalpine_s_cons)
            self.tech_solar_pvalpine.update_v_e_exp(v_e_pvalpine_s_exp)






        # -----------
        # Wind power:
        if 'wind_power' in self.tech_list:
            v_e_wp = (
                opt_results['carrier_prod'].loc['loc_wp_winter::wind_power_old::wp_electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['loc_wp_winter::wind_power_new::wp_electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['loc_wp_annual::wind_power_old::wp_electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['loc_wp_annual::wind_power_new::wp_electricity'].values*self.energy_scaling_factor
                )
            v_e_wp_exp = (
                opt_results['carrier_export'].loc['loc_wp_winter::wind_power_old::wp_electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_export'].loc['loc_wp_winter::wind_power_new::wp_electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_export'].loc['loc_wp_annual::wind_power_old::wp_electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_export'].loc['loc_wp_annual::wind_power_new::wp_electricity'].values*self.energy_scaling_factor
                )
            v_e_wp_cons = (v_e_wp - v_e_wp_exp)
            self.tech_wind_power.update_v_e(v_e_wp)
            self.tech_wind_power.update_v_e_exp(v_e_wp_exp)
            self.tech_wind_power.update_v_e_cons(v_e_wp_cons)
            
            # Installed capacities (used by the cost module):
            wp_cap = {
                tech: sum(
                    float(opt_results['energy_cap'].loc[f'{loc}::{tech}'])*self.energy_scaling_factor
                    for loc in ['loc_wp_annual', 'loc_wp_winter']
                    )
                for tech in ['wind_power_old', 'wind_power_new']
                }
            self.tech_wind_power.set_capacities_from_optimisation(
                cap_total_kW=wp_cap['wind_power_old'] + wp_cap['wind_power_new'],
                cap_new_kW=wp_cap['wind_power_new'],
                )
            
            # ----------------------------------------------
            # Check for solver violations in wind conversion:
            # ----------------------------------------------
            wind_power_unit_con = -(
                opt_results['carrier_con'].loc['loc_wp_winter::wind_power_unit::wp_electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_con'].loc['loc_wp_annual::wind_power_unit::wp_electricity'].values*self.energy_scaling_factor
                )
            wind_power_unit_prod = (
                opt_results['carrier_prod'].loc['loc_wp_winter::wind_power_unit::electricity'].values*self.energy_scaling_factor
                + opt_results['carrier_prod'].loc['loc_wp_annual::wind_power_unit::electricity'].values*self.energy_scaling_factor
                )
            
            # Wind power exported directly (v_e_wp_exp) does not pass the unit:
            difference_1 = wind_power_unit_con - v_e_wp_cons
            difference_2 = wind_power_unit_con - wind_power_unit_prod
            max_violation_1 = np.max(np.abs(difference_1))
            max_violation_2 = np.max(np.abs(difference_2))
            # Values above are already rescaled to kWh:
            max_violation_kWh = np.max([max_violation_1, max_violation_2])
            max_violation_scaled = max_violation_kWh / self.energy_scaling_factor

            if max_violation_kWh > C.MAX_VIOLATION_kWh:
                msg = (
                    f"Maximum constraint violation is {max_violation_kWh:.6f} kWh "
                    f"({max_violation_scaled:.6f} in scaled units). "
                    "This may be reduced by increasing bigM_value in optimisation.yaml. "
                    f"Currently allowed max. violation is {C.MAX_VIOLATION_kWh} kWh."
                )
                raise RuntimeError(msg)
            # ----------------------------------------------

        #--------
        #Hydrothermal Gasification
        if 'hydrothermal_gasification' in self.tech_list:
            v_gas_hg = opt_results['carrier_prod'].loc['New_Techs::hydrothermal_gasification::gas'].values*self.energy_scaling_factor
            self.tech_hydrothermal_gasification.update_v_gas(v_gas_hg)            
            # u_wet_bm_hg = self.tech_hydrothermal_gasification.get_u_wet_bm()
        
        else:
            v_gas_hg = null_array.copy()
            # u_wet_bm_hg = null_array.copy()
        
        #--------
        #Anaerobic Digesion Upgrade
        if 'anaerobic_digestion_upgrade' in self.tech_list:
            v_gas_agu = opt_results['carrier_prod'].loc['New_Techs::anaerobic_digestion_upgrade::gas'].values*self.energy_scaling_factor
            self.tech_anaerobic_digestion_upgrade.update_v_gas(v_gas_agu)            
            u_wet_bm_agu = self.tech_anaerobic_digestion_upgrade.get_u_wet_bm()
        
        else:
            v_gas_agu = null_array.copy()
            u_wet_bm_agu = null_array.copy()
            
        #--------
        #Anaerobic Digestion Upgrade Hydrogen
        if 'anaerobic_digestion_upgrade_hydrogen' in self.tech_list:
            u_wet_bm_aguh = -opt_results['carrier_con'].loc['New_Techs::anaerobic_digestion_upgrade_hydrogen::wet_biomass'].values*self.energy_scaling_factor
            u_e_aguh = -opt_results['carrier_con'].loc['New_Techs::anaerobic_digestion_upgrade_hydrogen::electricity'].values*self.energy_scaling_factor
            u_hyd_aguh = -opt_results['carrier_con'].loc['New_Techs::anaerobic_digestion_upgrade_hydrogen::hydrogen'].values*self.energy_scaling_factor
            v_gas_aguh = opt_results['carrier_prod'].loc['New_Techs::anaerobic_digestion_upgrade_hydrogen::gas'].values*self.energy_scaling_factor
            v_h_aguh = opt_results['carrier_prod'].loc['New_Techs::anaerobic_digestion_upgrade_hydrogen::heat_biomass'].values*self.energy_scaling_factor
            self.tech_anaerobic_digestion_upgrade_hydrogen.update_u_wet_bm(u_wet_bm_aguh)
            self.tech_anaerobic_digestion_upgrade_hydrogen.update_u_e(u_e_aguh)
            self.tech_anaerobic_digestion_upgrade_hydrogen.update_u_hyd(u_hyd_aguh)
            self.tech_anaerobic_digestion_upgrade_hydrogen.update_v_gas(v_gas_aguh)
            self.tech_anaerobic_digestion_upgrade_hydrogen.update_v_h(v_h_aguh)
            
        else:
            u_wet_bm_aguh = null_array.copy()
            u_e_aguh = null_array.copy()
            u_hyd_aguh = null_array.copy()
            v_gas_aguh = null_array.copy()
            v_h_aguh = null_array.copy()
        
        #--------
        #Anaerobic Digestion CHP
        if 'anaerobic_digestion_chp' in self.tech_list:
            u_wet_bm_aguc = -opt_results['carrier_con'].loc['New_Techs::anaerobic_digestion_chp::wet_biomass'].values*self.energy_scaling_factor
            v_e_aguc = opt_results['carrier_prod'].loc['New_Techs::anaerobic_digestion_chp::electricity'].values*self.energy_scaling_factor
            v_h_aguc = opt_results['carrier_prod'].loc['New_Techs::anaerobic_digestion_chp::heat_biomass'].values*self.energy_scaling_factor
            v_e_aguc_exp = opt_results['carrier_export'].loc['New_Techs::anaerobic_digestion_chp::electricity'].values*self.energy_scaling_factor
            self.tech_anaerobic_digestion_chp.update_u_wet_bm(u_wet_bm_aguc)
            self.tech_anaerobic_digestion_chp.update_v_e(v_e_aguc)
            self.tech_anaerobic_digestion_chp.update_v_h(v_h_aguc)
            self.tech_anaerobic_digestion_chp.update_v_e_exp(v_e_aguc_exp)
            
        else:
            u_wet_bm_aguc = null_array.copy()
            v_e_aguc = null_array.copy()
            v_h_aguc = null_array.copy()
            v_e_aguc_exp = null_array.copy()
            
        #--------
        #Wood Gasification Upgrade
        if 'wood_gasification_upgrade' in self.tech_list:
            u_wd_wgu = -opt_results['carrier_con'].loc['New_Techs::wood_gasification_upgrade::wood'].values*self.energy_scaling_factor
            u_e_wgu = -opt_results['carrier_con'].loc['New_Techs::wood_gasification_upgrade::electricity'].values*self.energy_scaling_factor
            v_gas_wgu = opt_results['carrier_prod'].loc['New_Techs::wood_gasification_upgrade::gas'].values*self.energy_scaling_factor
            v_h_wgu = opt_results['carrier_prod'].loc['New_Techs::wood_gasification_upgrade::heat_biomass'].values*self.energy_scaling_factor
            self.tech_wood_gasification_upgrade.update_u_wd(u_wd_wgu)
            self.tech_wood_gasification_upgrade.update_u_e(u_e_wgu)
            self.tech_wood_gasification_upgrade.update_v_gas(v_gas_wgu)
            self.tech_wood_gasification_upgrade.update_v_h(v_h_wgu)
            
        else:
            u_wd_wgu = null_array.copy()
            u_e_wgu = null_array.copy()
            v_gas_wgu = null_array.copy()
            v_h_wgu = null_array.copy()
            
        #--------
        #Wood Gasification Upgrade Hydrogen
        if 'wood_gasification_upgrade_hydrogen' in self.tech_list:
            u_wd_wguh = -opt_results['carrier_con'].loc['New_Techs::wood_gasification_upgrade_hydrogen::wood'].values*self.energy_scaling_factor
            u_e_wguh = -opt_results['carrier_con'].loc['New_Techs::wood_gasification_upgrade_hydrogen::electricity'].values*self.energy_scaling_factor
            u_hyd_wguh = -opt_results['carrier_con'].loc['New_Techs::wood_gasification_upgrade_hydrogen::hydrogen'].values*self.energy_scaling_factor
            v_gas_wguh = opt_results['carrier_prod'].loc['New_Techs::wood_gasification_upgrade_hydrogen::gas'].values*self.energy_scaling_factor
            v_h_wguh = opt_results['carrier_prod'].loc['New_Techs::wood_gasification_upgrade_hydrogen::heat_biomass'].values*self.energy_scaling_factor
            self.tech_wood_gasification_upgrade_hydrogen.update_u_wd(u_wd_wguh)
            self.tech_wood_gasification_upgrade_hydrogen.update_u_e(u_e_wguh)
            self.tech_wood_gasification_upgrade_hydrogen.update_u_hyd(u_hyd_wguh)
            self.tech_wood_gasification_upgrade_hydrogen.update_v_gas(v_gas_wguh)
            self.tech_wood_gasification_upgrade_hydrogen.update_v_h(v_h_wguh)
            
        else:
            u_wd_wguh = null_array.copy()
            u_e_wguh = null_array.copy()
            u_hyd_wguh = null_array.copy()
            v_gas_wguh = null_array.copy()
            v_h_wguh = null_array.copy()
            
        #--------
        #Wood Gasification CHP
        if 'wood_gasification_chp' in self.tech_list:
            u_wd_wguc = -opt_results['carrier_con'].loc['New_Techs::wood_gasification_chp::wood'].values*self.energy_scaling_factor
            v_e_wguc = opt_results['carrier_prod'].loc['New_Techs::wood_gasification_chp::electricity'].values*self.energy_scaling_factor
            v_h_wguc = opt_results['carrier_prod'].loc['New_Techs::wood_gasification_chp::heat_biomass'].values*self.energy_scaling_factor
            v_e_wguc_exp = opt_results['carrier_export'].loc['New_Techs::wood_gasification_chp::electricity'].values*self.energy_scaling_factor
            self.tech_wood_gasification_chp.update_u_wd(u_wd_wguc)
            self.tech_wood_gasification_chp.update_v_e(v_e_wguc)
            self.tech_wood_gasification_chp.update_v_h(v_h_wguc)
            self.tech_wood_gasification_chp.update_v_e_exp(v_e_wguc_exp)
            
        else:
            u_wd_wguc = null_array.copy()
            v_e_wguc = null_array.copy()
            v_h_wguc = null_array.copy()
            v_e_wguc_exp = null_array.copy()
            
        #--------
        #Hydrogen Production
        if 'hydrogen_production' in self.tech_list:
            v_hyd_hydp = opt_results['carrier_prod'].loc['New_Techs::hydrogen_production::hydrogen'].values*self.energy_scaling_factor
            self.tech_hydrogen_production.update_v_hyd(v_hyd_hydp)
            u_e_hydp = self.tech_hydrogen_production.get_u_e()
        else:
            v_hyd_hydp = null_array.copy()
            u_e_hydp = null_array.copy()
            
        #------------------
        # Biomass Totals
        if 'biomass' in self.tech_list:
            v_e_bm = v_e_aguc + v_e_wguc
            v_e_bm_exp = v_e_aguc_exp + v_e_wguc_exp
            v_e_bm_cons = v_e_bm - v_e_bm_exp
            v_h_bm = v_h_aguh + v_h_aguc + v_h_wgu + v_h_wguh + v_h_wguc
            if 'heat_biomass_curtailment' in self.tech_list_new:
                v_h_bm_curt = -opt_results['carrier_con'].loc['New_Techs::heat_biomass_curtailment::heat_biomass'].values*self.energy_scaling_factor
            else:
                v_h_bm_curt = null_array.copy()
            v_h_bm = v_h_bm - v_h_bm_curt # delivered to district heating
            self.tech_biomass.update_v_e(v_e_bm)
            self.tech_biomass.update_v_e_exp(v_e_bm_exp)
            self.tech_biomass.update_v_e_cons(v_e_bm_cons)
            self.tech_biomass.update_v_h(v_h_bm)
            self.tech_biomass.update_v_h_curt(v_h_bm_curt)

        #------------------
        # Biomass Supply
        s_wet_bm = opt_results['carrier_prod'].loc['Limited_Supplies::wet_biomass_supply::wet_biomass'].values*self.energy_scaling_factor
        s_wd = opt_results['carrier_prod'].loc['Limited_Supplies::wood_supply::wood'].values*self.energy_scaling_factor        
        self.supply.update_s_wet_bm(s_wet_bm)
        self.supply.update_s_wet_bm_rem(self.supply.get_s_wet_bm_pot() - s_wet_bm)
        self.supply.update_s_wd_consumption(s_wd) # Also sets the remaining local wood.
        
        # ------------------- 
        # Hydro Power (local):
        if 'hydro_power' in self.tech_list:
            v_e_hydro = (
                opt_results['carrier_prod'].loc['X1::hydro_power::electricity'].values*self.energy_scaling_factor
                )
            v_e_hydro_cons = (
                v_e_hydro
                -opt_results['carrier_export'].loc['X1::hydro_power::electricity'].values*self.energy_scaling_factor
                )
            v_e_hydro_exp = (
                opt_results['carrier_export'].loc['X1::hydro_power::electricity'].values*self.energy_scaling_factor
                )
            self.tech_hydro_power.update_v_e(v_e_hydro)
            self.tech_hydro_power.update_v_e_cons(v_e_hydro_cons)
            self.tech_hydro_power.update_v_e_exp(v_e_hydro_exp)
            
        # -------------------
        # CHP gas turbine:
        if 'chp_gt' in self.tech_list:
            v_e_chp_gt = opt_results['carrier_prod'].loc['X1::chp_gt_new::electricity'].values*self.energy_scaling_factor
            v_h_chp_gt = opt_results['carrier_prod'].loc['X1::chp_gt_new::heat_chpgt'].values*self.energy_scaling_factor
            if self.tech_chp_gt.get_allow_heat_export(): # carrier_export only exists with heat export
                v_h_chp_gt_waste = opt_results['carrier_export'].loc['X1::chp_gt_new::heat_chpgt'].values*self.energy_scaling_factor
            else:
                v_h_chp_gt_waste = 0.0*v_h_chp_gt
            v_h_chp_gt_con = v_h_chp_gt - v_h_chp_gt_waste
            
            self.tech_chp_gt.update_v_e(v_e_chp_gt)
            self.tech_chp_gt.update_v_h(v_h_chp_gt)
            self.tech_chp_gt.update_v_h_waste(v_h_chp_gt_waste)
            self.tech_chp_gt.update_v_h_con(v_h_chp_gt_con)

            if self.tech_chp_gt.get_deploy_existing():
                # TO BE IMPLEMENTED
                raise Exception("Existing CHP plants not yet implemented in Calliope get_optimal_output_df()!")
                
        # -------------------
        # Gas turbine (central plant):
        if 'gas_turbine_cp' in self.tech_list:
            v_e_gtcp = opt_results['carrier_prod'].loc['X1::gas_turbine_cp_exist::electricity'].values*self.energy_scaling_factor
            v_steam_gtcp = opt_results['carrier_prod'].loc['X1::gas_turbine_cp_exist::steam'].values*self.energy_scaling_factor
            v_steam_gtcp_surp = opt_results['carrier_export'].loc['X1::gas_turbine_cp_exist::steam'].values*self.energy_scaling_factor
            v_steam_gtcp_con = v_steam_gtcp - v_steam_gtcp_surp
            self.tech_gas_turbine_cp.update_v_e(v_e_gtcp)
            self.tech_gas_turbine_cp.update_v_steam(v_steam_gtcp)
            self.tech_gas_turbine_cp.update_v_steam_surp(v_steam_gtcp_surp)
            self.tech_gas_turbine_cp.update_v_steam_con(v_steam_gtcp_con)
            
        # -------------------
        # Wood boiler (steam generator):
        if 'wood_boiler_sg' in self.tech_list:
            v_steam_wbsg = opt_results['carrier_prod'].loc['X1::wood_boiler_sg_exist::steam'].values*self.energy_scaling_factor
            self.tech_wood_boiler_sg.update_v_steam(v_steam_wbsg)
            
        # -------------------
        # Steam turbine:
        if 'steam_turbine' in self.tech_list:
            v_e_st = opt_results['carrier_prod'].loc['X1::steam_turbine_exist::electricity'].values*self.energy_scaling_factor
            v_h_st = opt_results['carrier_prod'].loc['X1::steam_turbine_exist::heat_st'].values*self.energy_scaling_factor
            if self.tech_steam_turbine.get_allow_heat_export(): # carrier_export only exists with heat export
                v_h_st_waste = opt_results['carrier_export'].loc['X1::steam_turbine_exist::heat_st'].values*self.energy_scaling_factor
            else:
                v_h_st_waste = 0.0*v_h_st
            v_h_st_con = v_h_st - v_h_st_waste

            self.tech_steam_turbine.update_v_e(v_e_st)
            self.tech_steam_turbine.update_v_h(v_h_st)
            self.tech_steam_turbine.update_v_h_waste(v_h_st_waste)
            self.tech_steam_turbine.update_v_h_con(v_h_st_con)



            if 'gas_turbine_cp' in self.tech_list:
                self.tech_steam_turbine.compute_v_e_gtcp(self.tech_gas_turbine_cp)
                self.tech_steam_turbine.compute_v_h_gtcp(self.tech_gas_turbine_cp)
            if 'wood_boiler_sg' in self.tech_list:
                self.tech_steam_turbine.compute_v_e_wbsg(self.tech_wood_boiler_sg)
                self.tech_steam_turbine.compute_v_h_wbsg(self.tech_wood_boiler_sg)
            
        # -------------------
        # Waste-to-energy plant:
        if 'waste_to_energy' in self.tech_list:
            v_e_wte = opt_results['carrier_prod'].loc['X1::waste_to_energy_exist::electricity'].values*self.energy_scaling_factor
            v_h_wte = opt_results['carrier_prod'].loc['X1::waste_to_energy_exist::heat_wte'].values*self.energy_scaling_factor
            v_h_wte_waste = opt_results['carrier_export'].loc['X1::waste_to_energy_exist::heat_wte'].values*self.energy_scaling_factor
            v_h_wte_con = v_h_wte - v_h_wte_waste
            
            self.tech_waste_to_energy.update_v_e(v_e_wte)
            self.tech_waste_to_energy.update_v_h(v_h_wte)
            self.tech_waste_to_energy.update_v_h_waste(v_h_wte_waste)
            self.tech_waste_to_energy.update_v_h_con(v_h_wte_con)


        # -------------------
        # Heat pump (central plant):
        if self.heat_pump_cp_deployed:
            u_e_hpcp = null_array.copy()
            v_h_hpcp = null_array.copy()
            for k in self.tech_heat_pump_cp.keys():
                v_h_hpcp_loc = opt_results['carrier_prod'].loc['X1::'+k+'_exist::heat_hpcp'].values*self.energy_scaling_factor
                self.tech_heat_pump_cp[k].update_v_h(v_h_hpcp_loc)
                v_h_hpcp += v_h_hpcp_loc
                u_e_hpcp += self.tech_heat_pump_cp[k].get_u_e()

        else:            
            u_e_hpcp = null_array.copy()

        # -------------------
        # Heat pump (central plant, from low temperature heat):
        if 'heat_pump_cp_lt' in self.tech_list:
            v_h_hpcplt = opt_results['carrier_prod'].loc['X1::heat_pump_cp_lt_exist::heat_hpcplt'].values*self.energy_scaling_factor
            self.tech_heat_pump_cp_lt.update_v_h(v_h_hpcplt)
            u_e_hpcplt = self.tech_heat_pump_cp_lt.get_u_e()

        else:            
            u_e_hpcplt = null_array.copy()

        # -------------------
        # Oil boiler (central plant):
        if 'oil_boiler_cp' in self.tech_list:
            v_h_obcp = opt_results['carrier_prod'].loc['X1::oil_boiler_cp_exist::heat_obcp'].values*self.energy_scaling_factor
            self.tech_oil_boiler_cp.update_v_h(v_h_obcp)
            # u_oil_obcp = self.tech_oil_boiler_cp.get_u_oil()
        
        # else:            
            # u_oil_obcp = null_array.copy()

        # -------------------
        # Electric heater (central plant):
        if 'electric_heater_cp' in self.tech_list:
            v_h_ehcp = opt_results['carrier_prod'].loc['X1::electric_heater_cp_exist::heat_ehcp'].values*self.energy_scaling_factor
            self.tech_electric_heater_cp.update_v_h(v_h_ehcp)
            u_e_ehcp = self.tech_electric_heater_cp.get_u_e()
        else:
            u_e_ehcp = null_array.copy()

        # -------------------
        # Wood boiler (central plant):
        if 'wood_boiler_cp' in self.tech_list:
            v_h_wbcp = opt_results['carrier_prod'].loc['X1::wood_boiler_cp_exist::heat_wbcp'].values*self.energy_scaling_factor
            self.tech_wood_boiler_cp.update_v_h(v_h_wbcp)

        # -------------------
        # Deep_Geothermal
        if 'deep_geothermal' in self.tech_list:

            v_h_dgt = opt_results['carrier_prod'].loc['X1::deep_geothermal_exists::heat_dgt'].values*self.energy_scaling_factor
            self.tech_deep_geothermal.update_v_h(v_h_dgt)

        # -------------------
        # Heat_demand_manual
        if 'heat_demand_manual' in self.tech_list:

            d_h_m = - opt_results['carrier_con'].loc['X1::heat_demand_manual_exists::heat'].values*self.energy_scaling_factor
            self.tech_heat_demand_manual.update_d_h(d_h_m)

        # -------------------
        # Waste_heat
        if 'waste_heat' in self.tech_list:
            v_h_wh_l = []
            for i in range(self.tech_waste_heat.number_of_instances):

                v_h_wh_l.append(opt_results['carrier_prod'].loc['X1::waste_heat_exists_'+str(i)+'::heat_wh'].values*self.energy_scaling_factor)
            self.tech_waste_heat.update_v_h(np.array(v_h_wh_l))

        # -------------------
        # Waste_heat_low_temperature
        if 'waste_heat_low_temperature' in self.tech_list:
            v_hlt_whlt_l = []
            for i in range(self.tech_waste_heat_low_temperature.number_of_instances):

                v_hlt_whlt_l.append(opt_results['carrier_prod'].loc['X1::waste_heat_low_temperature_exists_'+str(i)+'::heatlt'].values*self.energy_scaling_factor)
            self.tech_waste_heat_low_temperature.update_v_hlt(np.array(v_hlt_whlt_l))
            
        # -------------------
        # Gas boiler (central plant):
        if 'gas_boiler_cp' in self.tech_list:
            v_h_gbcp = opt_results['carrier_prod'].loc['X1::gas_boiler_cp_exist::heat_gbcp'].values*self.energy_scaling_factor
            self.tech_gas_boiler_cp.update_v_h(v_h_gbcp)

        # -------------------
        # Resources import:
        m_oil = (
            opt_results['carrier_prod'].loc['New_Techs::oil_supply::oil'].values*self.energy_scaling_factor
            + opt_results['carrier_prod'].loc['X1::oil_supply::oil'].values*self.energy_scaling_factor
            )
        m_gas = (
            opt_results['carrier_prod'].loc['New_Techs::gas_supply::gas'].values*self.energy_scaling_factor
            + opt_results['carrier_prod'].loc['X1::gas_supply::gas'].values*self.energy_scaling_factor
            )
        m_wd = (
            opt_results['carrier_prod'].loc['New_Techs::wood_supply_import::wood'].values*self.energy_scaling_factor
            + opt_results['carrier_prod'].loc['X1::wood_supply_import::wood'].values*self.energy_scaling_factor
            )
        self.supply.update_m_oil(m_oil)
        self.supply.update_m_gas(m_gas)
        self.supply.update_m_wd(m_wd)
        

        # -------------------
        # Demand:

        if self.ev_flex_flag:
            
            d_e_ev = (
                -opt_results['carrier_con'].loc['X1::demand_electricity_ev_pd::electricity'].values*self.energy_scaling_factor
                -opt_results['carrier_con'].loc['X1::demand_electricity_ev_delta::electricity'].values*self.energy_scaling_factor
                )
            # tmp_dict = {
            #     'd_e_ev_pd':-opt_results['carrier_con'].loc['X1::demand_electricity_ev_pd::electricity'].values,
            #     'd_e_ev_delta':-opt_results['carrier_con'].loc['X1::demand_electricity_ev_delta::electricity'].values,
            #     'd_e_ev':d_e_ev,
            #     'd_e_ev_cp':self.energy_demand.get_d_e_ev_cp(),
            #     'flexibility_ev':opt_results['carrier_prod'].loc['X1::flexibility_ev::flexible_electricity'].values,
            #     }
            # tmp_df_ev = pd.DataFrame(tmp_dict)
            # tmp_df_ev.to_csv('tmp_results_for_testing/df_d_e_ev.csv')
        else:
            d_e_ev = -opt_results['carrier_con'].loc['X1::demand_electricity_ev::electricity'].values*self.energy_scaling_factor
        
        d_e = (
            -opt_results['carrier_con'].loc['X1::demand_electricity_baseline::electricity'].values*self.energy_scaling_factor
            # -opt_results['carrier_con'].loc['X1::demand_electricity_ev::electricity'].values
            + d_e_ev
            + u_e_hp
            + u_e_eh
            + u_e_ehcp
            + u_e_hpcp
            + u_e_hpcplt
            + u_e_aguh
            + u_e_wgu
            + u_e_wguh
            + u_e_hydp
            )         
        d_e_baseline = (
            -opt_results['carrier_con'].loc['X1::demand_electricity_baseline::electricity'].values*self.energy_scaling_factor
            )        
        d_e_h = u_e_hp + u_e_eh + u_e_hpcp + u_e_hpcplt + u_e_ehcp

        # flex_label
        if self.building_inertia_flex_flag:
            d_h = self.energy_demand.get_d_h()
            losses = np.zeros(len(d_h)) # losses of virtual storages (are part of heat demand)
            flex_systems = self.building_inertia_flex.get_flex_systems()
            for i, (key, acr) in enumerate(flex_systems.items()):
                # key: full tech name (e.g., 'heat_pump')
                # acr: acronym (e.g., 'hp' for heat pump)
                losses = losses + self.building_inertia_flex.get_list_l_q_h()[i]

            d_h_flex = (
                -opt_results['carrier_con'].loc['X1::demand_heat::heat'].values*self.energy_scaling_factor
                + losses
                )

        else:
            d_h = -opt_results['carrier_con'].loc['X1::demand_heat::heat'].values*self.energy_scaling_factor
            d_h_flex = d_h
        
        self.energy_demand.update_d_e(d_e)
        self.energy_demand.update_d_e_baseline(d_e_baseline)
        self.energy_demand.update_d_e_h(d_e_h)
        self.energy_demand.update_d_e_ev(d_e_ev)
        self.energy_demand.update_d_h(d_h)
        self.energy_demand.update_d_h_flex(d_h_flex)
        
        # Unmet demand:
        unmet_keys = self.__get_unmet_demand_keys()
        unmet = {
            col: sum(
                (opt_results['unmet_demand'].loc[key].values*self.energy_scaling_factor
                 for key in keys),
                np.array([0.0]*n_hours)
                )
            for col, keys in unmet_keys.items()
            }
        d_e_unmet = unmet['d_e_unmet']
        d_h_unmet = unmet['d_h_unmet']
        d_h_unmet_dhn = unmet['d_h_unmet_dhn']

        self.energy_demand.update_d_e_unmet(d_e_unmet)
        self.energy_demand.update_d_h_unmet(d_h_unmet)
        self.energy_demand.update_d_h_unmet_dhn(d_h_unmet_dhn)

        # -------------------
        # Electricity import:
        if 'grid_supply' in self.tech_list:
            m_e =\
                opt_results['carrier_prod'].loc['Grid_Connection_Node::grid_supply::electricity'].values*self.energy_scaling_factor
            # Solver tolerances can give slightly negative values; accept them as in the
            # negative value check of the results (C.NEG_ACC):
            m_e = np.where((m_e < 0) & (m_e >= C.NEG_ACC), 0.0, m_e)
                
            # Recalculate electricity mix:
            self.tech_grid_supply.update_m_e(m_e)

        if 'grid_export' in self.tech_list:
            f_e =\
                -opt_results['carrier_con'].loc['Grid_Connection_Node::grid_export::electricity'].values*self.energy_scaling_factor
                
            if len(self.grid_export_techs) == 0:
                # Recalculate electricity mix:
                self.tech_grid_export.update_f_e(f_e)
            else:
                # Export through the general exit (f_e) and the exits of the
                # technologies with own feed-in tariff:
                dict_f_e_tech = {
                    tech: -opt_results['carrier_con'].loc[
                        f'Grid_Connection_Node::grid_export_{tech}::electricity'
                        ].values*self.energy_scaling_factor
                    for tech in self.grid_export_techs
                    }
                self.tech_grid_export.update_f_e_exits(f_e, dict_f_e_tech)
                self.__check_grid_export_tech_results(opt_results, dict_f_e_tech)

            # Assign the export through the grid to the generators (so far,
            # their export only contains the direct export):
            self.__allocate_grid_export()

        # -------------------
        # National generation:
        if 'national_generation' in self.tech_list:
            dict_v_e_nat = {
                g: opt_results['carrier_prod'].loc[f'Grid_Connection_Node::national_{g}::electricity'].values*self.energy_scaling_factor
                for g in self.tech_national_generation.get_generators()
                }
            
            # Set small negative values (numerical inaccuracies of the solver) to 0:
            for g, v_e in dict_v_e_nat.items():
                v_e[(v_e < 0) & (v_e >= C.NEG_ACC)] = 0.0
            
            self.tech_national_generation.update_v_e(dict_v_e_nat)
            
            self.__check_national_generation_results(opt_results)

        # -------------------
        # Thermal energy storage: # LOSSES TO BE ADDED
        if 'tes' in self.tech_list:
            v_h_tes = opt_results['carrier_prod'].loc['X1::tes::heat_tes'].values*self.energy_scaling_factor
            u_h_tes = -opt_results['carrier_con'].loc['X1::tes::heat_tes'].values*self.energy_scaling_factor
            q_h_tes = opt_results['storage'].loc['X1::tes'].values*self.energy_scaling_factor
            cap_tes = float(opt_results['storage_cap'].loc['X1::tes'].values*self.energy_scaling_factor)

            self.tech_tes.update_v_h(v_h_tes)
            self.tech_tes.update_u_h(u_h_tes)
            self.tech_tes.update_q_h(q_h_tes)
            if cap_tes > 0:
                self.tech_tes.update_sos(q_h_tes / cap_tes)
            else:
                self.tech_tes.update_sos(q_h_tes *0)
            self.tech_tes.update_cap(cap_tes)

# -------------------
        # Thermal energy storage sites: # LOSSES TO BE ADDED
        if 'tes_sites' in self.tech_list:

            list_of_sitekeys = self.tech_tes_sites.get_list_of_sitekeys()
            sites_list = self.tech_tes_sites.get_sites_list()


            for site_indexval in range(len(list_of_sitekeys)):
                sitekeys = list_of_sitekeys[site_indexval]
                for subsite in sitekeys:
                    t = subsite.split("_")[-1]

                    v_h_tessite = opt_results['carrier_prod'].loc['X1::'+subsite+'::heat_'+subsite].values*self.energy_scaling_factor
                    u_h_tessite = -opt_results['carrier_con'].loc['X1::'+subsite+'::heat_'+subsite].values*self.energy_scaling_factor
                    q_h_tessite = opt_results['storage'].loc['X1::'+subsite].values*self.energy_scaling_factor

                    cap_tessite = float(opt_results['storage_cap'].loc['X1::'+subsite].values*self.energy_scaling_factor)

                    

                    self.tech_tes_sites.set_u_h_site_type(u_h_tessite, site_indexval, t)
                    self.tech_tes_sites.set_v_h_site_type(v_h_tessite, site_indexval, t)
                    self.tech_tes_sites.set_q_h_site_type(q_h_tessite, site_indexval, t)

                    self.tech_tes_sites.set_cap_site_type(cap_tessite, site_indexval, t)
                    if subsite[-4:] == 'ltlt':

                        name = sites_list[site_indexval]['name']
                        u_hht_to_hlt = (opt_results['carrier_prod'].loc['X1::conv_'+name+'_htht_to_'+name+'_ltlt::heat_'+subsite]*self.energy_scaling_factor
                         +opt_results['carrier_prod'].loc['X1::conv_'+name+'_htlt_to_'+name+'_ltlt::heat_'+subsite]*self.energy_scaling_factor)
                        self.tech_tes_sites.set_u_hht_to_hlt(
                            u_hht_to_hlt+self.tech_tes_sites.get_u_hht_to_hlt(site_indexval)
                            , site_indexval)
                    if subsite[-4:] == 'htlt':
                        name = sites_list[site_indexval]['name']
                        
                        u_hht_to_hlt = opt_results['carrier_prod'].loc['X1::conv_'+name+'_lt_to_'+'heatlt_htlt::heatlt']*self.energy_scaling_factor-v_h_tessite
                        self.tech_tes_sites.set_u_hht_to_hlt(
                            u_hht_to_hlt+self.tech_tes_sites.get_u_hht_to_hlt(site_indexval)
                            , site_indexval)



                    self.tech_tes_sites.update_soc_site_type(site_indexval, t)
                    self.tech_tes_sites.update_losses_site_type(site_indexval, t)


        # -------------------
        # Thermal energy storage - decentralised: # LOSSES TO BE ADDED
        if 'tes_decentralised' in self.tech_list:
            v_h_tesdc = opt_results['carrier_prod'].loc['X1::tes_decentralised::heat_tesdc'].values*self.energy_scaling_factor
            u_h_tesdc = -opt_results['carrier_con'].loc['X1::tes_decentralised::heat_tesdc'].values*self.energy_scaling_factor
            q_h_tesdc = opt_results['storage'].loc['X1::tes_decentralised'].values*self.energy_scaling_factor
            cap_tesdc = float(opt_results['storage_cap'].loc['X1::tes_decentralised'].values*self.energy_scaling_factor)

            self.tech_tes_decentralised.update_v_h(v_h_tesdc)
            self.tech_tes_decentralised.update_u_h(u_h_tesdc)
            self.tech_tes_decentralised.update_q_h(q_h_tesdc)
            if cap_tesdc > 0:
                self.tech_tes_decentralised.update_sos(q_h_tesdc / cap_tesdc)
            else:
                self.tech_tes_decentralised.update_sos(q_h_tesdc * 0)
            self.tech_tes_decentralised.update_cap(cap_tesdc)
        # -------------------
        # Battery energy storage:
        if 'bes' in self.tech_list:
            v_e_bes = opt_results['carrier_prod'].loc['X1::bes::electricity'].values*self.energy_scaling_factor
            u_e_bes = -opt_results['carrier_con'].loc['X1::bes::electricity'].values*self.energy_scaling_factor
            q_e_bes = opt_results['storage'].loc['X1::bes'].values*self.energy_scaling_factor
            cap_bes = float(opt_results['storage_cap'].loc['X1::bes'].values*self.energy_scaling_factor)

            self.tech_bes.update_v_e(v_e_bes)
            self.tech_bes.update_u_e(u_e_bes)
            self.tech_bes.update_q_e(q_e_bes)
            if cap_bes > 0:
                self.tech_bes.update_sos(q_e_bes / cap_bes)
            else:
                self.tech_bes.update_sos(q_e_bes *0)
            self.tech_bes.update_cap(cap_bes)

        # -------------------
        # Gas tank energy storage:
        if 'gtes' in self.tech_list:
            v_gas_gtes = opt_results['carrier_prod'].loc['X1::gtes::gas'].values*self.energy_scaling_factor
            u_gas_gtes = -opt_results['carrier_con'].loc['X1::gtes::gas'].values*self.energy_scaling_factor
            q_gas_gtes = opt_results['storage'].loc['X1::gtes'].values*self.energy_scaling_factor
            cap_gtes = float(opt_results['storage_cap'].loc['X1::gtes'].values*self.energy_scaling_factor)

            self.tech_gtes.update_v_gas(v_gas_gtes)
            self.tech_gtes.update_u_gas(u_gas_gtes)
            self.tech_gtes.update_q_gas(q_gas_gtes)
            if cap_gtes > 0:
                self.tech_gtes.update_sos(q_gas_gtes / cap_gtes)
            else:
                self.tech_gtes.update_sos(q_gas_gtes * 0)
            self.tech_gtes.update_cap(cap_gtes)

        # -------------------
        # Wood storage:
        if 'ws' in self.tech_list:
            v_wd_ws = opt_results['carrier_prod'].loc['X1::ws::wood'].values*self.energy_scaling_factor
            u_wd_ws = -opt_results['carrier_con'].loc['X1::ws::wood'].values*self.energy_scaling_factor
            q_wd_ws = opt_results['storage'].loc['X1::ws'].values*self.energy_scaling_factor
            cap_ws = float(opt_results['storage_cap'].loc['X1::ws'].values*self.energy_scaling_factor)

            self.tech_ws.update_v_wd(v_wd_ws)
            self.tech_ws.update_u_wd(u_wd_ws)
            self.tech_ws.update_q_wd(q_wd_ws)
            if cap_ws > 0:
                self.tech_ws.update_sos(q_wd_ws / cap_ws)
            else:
                self.tech_ws.update_sos(q_wd_ws * 0)
            self.tech_ws.update_cap(cap_ws)


        # -------------------
        # Hydrogen energy storage:
        if 'hes' in self.tech_list:

            # print(opt_results['carrier_prod'])
            # exit()

            v_hyd_hes = opt_results['carrier_prod'].loc['New_Techs::hes::hydrogen'].values*self.energy_scaling_factor
            u_hyd_hes = -opt_results['carrier_con'].loc['New_Techs::hes::hydrogen'].values*self.energy_scaling_factor
            q_hyd_hes = opt_results['storage'].loc['New_Techs::hes'].values*self.energy_scaling_factor
            cap_hes = float(opt_results['storage_cap'].loc['New_Techs::hes'].values*self.energy_scaling_factor)

            self.tech_hes.update_v_hyd(v_hyd_hes)
            self.tech_hes.update_u_hyd(u_hyd_hes)
            self.tech_hes.update_q_hyd(q_hyd_hes)
            if cap_hes > 0:
                self.tech_hes.update_sos(q_hyd_hes / cap_hes)
            else:
                self.tech_hes.update_sos(q_hyd_hes *0)

            self.tech_hes.update_cap(cap_hes)

        # -------------------------------------------------------------------------
        # Extract costs:
        
        objective_monetary = self.scen_techs['optimisation']['objective_monetary']
        objective_co2 = self.scen_techs['optimisation']['objective_co2']
        objective_ess = self.scen_techs['optimisation']['objective_ess']
        objective_tss = self.scen_techs['optimisation']['objective_tss']

        if objective_ess > 0 or objective_tss > 0:
            raise ValueError("objective_ess or objective_tss > 0: Not yet implemented.")

        if objective_monetary == 0:
            raise RuntimeWarning("objective_monetary set to 0. This leads to unreasonable results and makes it impossible to reliably determine total costs.")
        

        dict_total_costs = {}
        dict_total_costs['monetary'] = {}
        dict_total_costs['co2'] = {}
        dict_total_costs['objective'] = {}
        
        # Array; total levelised costs. Calliope divides the costs by the scaled
        # energy production (kWh / energy_scaling_factor), hence the conversion
        # back to costs per kWh:
        tmp_tlc =\
            opt_results['total_levelised_cost'] / self.energy_scaling_factor
        
        dict_total_costs['monetary']['electricity_tlc'] =\
            float(tmp_tlc.loc['electricity'].loc['monetary'].values)
        dict_total_costs['monetary']['heat_tlc'] =\
            float(tmp_tlc.loc['heat'].loc['monetary'].values)
        calliope_cost_sum_monetary =\
            float(opt_results['cost'].loc['monetary'].values.sum())
        dict_total_costs['monetary']['total'] = calliope_cost_sum_monetary
            
        dict_total_costs['co2']['electricity_tlc'] =\
            float(tmp_tlc.loc['electricity'].loc['emissions_co2'].values)
        dict_total_costs['co2']['heat_tlc'] =\
            float(tmp_tlc.loc['heat'].loc['emissions_co2'].values)
        dict_total_costs['co2']['total'] =\
            float(opt_results['cost'].loc['emissions_co2'].values.sum())

        dict_total_costs['objective']['total'] =\
            float(opt_results.attrs.get("objective_function_value"))
        # Penalty for unmet demand and unused supply (bigM_value; contained
        # in the objective, not a cost):
        dict_total_costs['objective']['unmet_demand_penalty'] =\
            self.unmet_demand_penalty

        if objective_monetary > 0:
            # Derived from the objective, which also contains costs added by
            # custom constraints (e.g. minimum size of TES sites) that are not
            # part of Calliope's cost sum. The penalty is not a cost:
            dict_total_costs['monetary']['total'] =\
                (dict_total_costs['objective']['total']
                 - objective_co2*dict_total_costs['co2']['total']
                 - self.unmet_demand_penalty
                 )/objective_monetary

        # Calliope's levelised costs use Calliope's own cost sum, which does
        # not contain costs added by custom constraints (e.g. TES site base
        # capex/maintenance). Rescale so that tlc = monetary total / production,
        # consistent with dict_total_costs['monetary']['total']. (Custom
        # constraints add only monetary costs, so the co2 tlc values are not
        # affected.)
        if abs(calliope_cost_sum_monetary) > 1e-9:
            scale = (dict_total_costs['monetary']['total']
                     / calliope_cost_sum_monetary)
            for key in ['electricity_tlc', 'heat_tlc']:
                dict_total_costs['monetary'][key] *= scale
        elif abs(dict_total_costs['monetary']['total']) > 1e-9:
            warnings.warn("Calliope monetary cost sum is zero; monetary tlc "
                          "values do not include custom-constraint costs.")

        # Add the fixed traffic term only after recovering monetary costs from
        # the solver objective, which contains the dispatch-dependent part.
        dict_total_costs['co2']['mobility_fuels'] = self.fixed_mobility_co2
        dict_total_costs['co2']['total'] += self.fixed_mobility_co2
        dict_total_costs['objective']['total'] += objective_co2 * self.fixed_mobility_co2

        return dict_total_costs
    
    # def __build_input_dict(self, rerun_eps=False, eps_n='inf'):
    def __build_input_dict(self):
        
        model_dict = self.__create_model_dict()
        tech_groups_dict = self.__create_tech_groups_dict()
        techs_dict = self.__create_techs_dict()
        loc_dict = self.__create_location_dict()
        links_dict = self.__create_links_dict()
        run_dict = self.__create_run_dict()
        group_constraints_dict = self.__create_group_constraints_dict()
            # rerun_eps=rerun_eps,
            # eps_n=eps_n
            # )
        
        # =====================================================================
        # TEMPORARY FOR TESTING: PRINT DICTS TO YAML FILES
        # ---------        
        # import dem_helper
        # dem_helper.save_calliope_dicts_to_yaml(
        #     "tmp_results_for_testing",
        #     model_dict,
        #     tech_groups_dict,
        #     techs_dict,
        #     loc_dict,
        #     links_dict,
        #     run_dict
        #     )       
        # =====================================================================
        
        input_dict = {
            'model':model_dict,
            'tech_groups':tech_groups_dict,
            'techs':techs_dict,
            'locations':loc_dict,
            'links':links_dict,
            'run':run_dict,
            'group_constraints':group_constraints_dict,#{
            #     'constant_heat_sources':{
            #             'techs':[
            #                 'heat_pump_old',
            #                 'heat_pump_new',
            #                 'electric_heater_old',
            #                 'oil_boiler_old',
            #                 'oil_boiler_new',
            #                 'gas_boiler_old',
            #                 'gas_boiler_new',
            #                 'wood_boiler_old',
            #                 'wood_boiler_new',
            #                 'district_heating',
            #                 ], # ensure techs are spelled correctly!
            #             'locs':['New_Techs', 'X1',],
            #             'demand_share_per_timestep_decision':{
            #                 'heat':None, # if set to 'None', the optimiser chooses a constant value; if a value is given (e.g. 0.2), this value will be used as constant share
            #                 },
            #             },
            # #     'new_oil_boiler_share':{
            # #         'techs':['oil_boiler_new', 'chp_gt_new'], # ensure techs are spelled correctly!
            # #         'locs':['New_Techs', 'X1'],
            # #         'demand_share_per_timestep_decision':{
            # #             'heat':None, # if set to 'None', the optimiser chooses a constant value; if a value is given (e.g. 0.2), this value will be used as constant share
            # #             },
            # #         },
            # #     'old_oil_boiler_share':{
            # #         'techs':['oil_boiler_old'],
            # #         'locs':['New_Techs', 'X1'],
            # #         'demand_share_per_timestep_equals':{
            # #             'heat':0.0,
            # #             },
            # #         },
            # #     'systemwide_co2_cap':{
            # #         'cost_max':{
            # #             'emissions_co2':3.5e6,
            # #             }
            # #         },
            #     }
            }
        
        return input_dict
        
    def __create_model_dict(self):

        model_dict = {
            'name':self.com_name,
            'calliope_version':'0.6.10', #'0.6.8', # !!! How to handle the model version dynamically?
            'timeseries_data_path':'timeseries_data',
            # 'subset_time':['2050-02-01', '2050-02-15']
            }

        return model_dict
    
    def __create_tech_groups_dict(self):
        
        tech_groups_dict = {}

        if 'electric_heater' in self.tech_list:
            tech_groups_dict =\
                self.tech_electric_heater.create_tech_groups_dict(
                    tech_groups_dict
                    )
                    
        # if 'solar_thermal' in self.tech_list:
        #     tech_groups_dict = self.tech_solar_thermal.create_tech_groups_dict(
        #         tech_groups_dict
        #         )
            
        if 'solarthermal_rooftop' in self.tech_list:
            tech_groups_dict = self.tech_solarthermal_rooftop.create_tech_groups_dict(
                tech_groups_dict
                )

            
        # if 'solar_pv' in self.tech_list:
        #     tech_groups_dict = self.tech_solar_pv.create_tech_groups_dict(
        #         tech_groups_dict
        #         )
            
        if 'solar_pvrooftop' in self.tech_list:
            tech_groups_dict = self.tech_solar_pvrooftop.create_tech_groups_dict(
                tech_groups_dict
                )

        if 'solar_pvalpine' in self.tech_list:
            tech_groups_dict = self.tech_solar_pvalpine.create_tech_groups_dict(
                tech_groups_dict
                )


        if 'wind_power' in self.tech_list:
            tech_groups_dict = self.tech_wind_power.create_tech_groups_dict(
                tech_groups_dict
                )
            
        if 'heat_pump' in self.tech_list:
            tech_groups_dict = self.tech_heat_pump.create_tech_groups_dict(
                tech_groups_dict
                )
                        
        if 'oil_boiler' in self.tech_list:
            tech_groups_dict = self.tech_oil_boiler.create_tech_groups_dict(
                tech_groups_dict
                )
            
        if 'gas_boiler' in self.tech_list:
            tech_groups_dict = self.tech_gas_boiler.create_tech_groups_dict(
                tech_groups_dict
                )
            
        if 'wood_boiler' in self.tech_list:
            tech_groups_dict = self.tech_wood_boiler.create_tech_groups_dict(
                tech_groups_dict
                )
            
        if 'chp_gt' in self.tech_list:
            tech_groups_dict = self.tech_chp_gt.create_tech_groups_dict(
                tech_groups_dict
                )
            
        if 'gas_turbine_cp' in self.tech_list:
            tech_groups_dict =\
                self.tech_gas_turbine_cp.create_tech_groups_dict(
                    tech_groups_dict
                    )
            
        if 'steam_turbine' in self.tech_list:
            tech_groups_dict = self.tech_steam_turbine.create_tech_groups_dict(
                tech_groups_dict
                )
            
        if 'wood_boiler_sg' in self.tech_list:
            tech_groups_dict =\
                self.tech_wood_boiler_sg.create_tech_groups_dict(
                    tech_groups_dict
                    )
        
        if 'waste_to_energy' in self.tech_list:
            tech_groups_dict =\
                self.tech_waste_to_energy.create_tech_groups_dict(
                    tech_groups_dict
                    )
                

        if self.heat_pump_cp_deployed:
            for k in self.tech_heat_pump_cp.keys():
                tech_groups_dict =\
                    self.tech_heat_pump_cp[k].create_tech_groups_dict(
                        tech_groups_dict
                        )

        if 'heat_pump_cp_lt' in self.tech_list:
            tech_groups_dict =\
                self.tech_heat_pump_cp_lt.create_tech_groups_dict(
                    tech_groups_dict
                    )

        if 'oil_boiler_cp' in self.tech_list:
            tech_groups_dict =\
                self.tech_oil_boiler_cp.create_tech_groups_dict(
                    tech_groups_dict
                    )
            
        if 'electric_heater_cp' in self.tech_list:
            tech_groups_dict =\
                self.tech_electric_heater_cp.create_tech_groups_dict(
                    tech_groups_dict
                    )


        if 'wood_boiler_cp' in self.tech_list:
            tech_groups_dict =\
                self.tech_wood_boiler_cp.create_tech_groups_dict(
                    tech_groups_dict
                    )

        if 'waste_heat' in self.tech_list:
            tech_groups_dict =\
                self.tech_waste_heat.create_tech_groups_dict(
                    tech_groups_dict
                    )
            
        if 'deep_geothermal' in self.tech_list:
            tech_groups_dict =\
                self.tech_deep_geothermal.create_tech_groups_dict(
                    tech_groups_dict
                    )
            
        if 'waste_heat_low_temperature' in self.tech_list:
            tech_groups_dict =\
                self.tech_waste_heat_low_temperature.create_tech_groups_dict(
                    tech_groups_dict
                    )

        if 'gas_boiler_cp' in self.tech_list:
            tech_groups_dict =\
                self.tech_gas_boiler_cp.create_tech_groups_dict(
                    tech_groups_dict
                    )


        return tech_groups_dict

    def __create_techs_dict(self):
        
        # Define colors:
        colors = {
            'demand_electricity':'#072486',
            'demand_heat':'#660507',
            'heat_pump':'#860720',
            'electric_heater':"#F27D52",
            'oil_boiler':'#8E2999',
            'oil_boiler_cp':'#8E2999',
            'electric_heater_cp':'#F27D52',
            'wood_boiler_cp':'#af3420',
            'oil_supply':'#8E2999',
            'gas_boiler':'#001A1A',
            'gas_boiler_cp':'#001A1A',
            'gas_supply':'#001A1A',
            'wood_boiler':'#8C3B0C',
            'wood_supply':'#8C3B0C',
            'district_heating':'#ff99bb',
            'solar_thermal':'#ff99bb', # TBC
            'solar_pv':'#F9D956',
            'hydro_power': '#0000FF',
            'wind_power': '#3333FF',
            'grid_supply':'#C5ABE3',
            'national_generation':'#8D6FB8',
            'grid_export':"#98EBDD",
            'tes':'#EF008C',
            'tes_sites':'#EF008C',
            'tes_decentralised':'#EF008C',
            'bes': '#229954',
            'gtes': '#000000',
            'ws': "#DFA12E",
            'hes': '#87CEEB',
            'chp_gt':'#16FFCA',
            'gas_turbine_cp':'#FFCC00',
            'steam_turbine':'#FF2300',
            'wood_boiler_sg':'D5C175',
            'waste_to_energy':'#A2D575',
            'heat_pump_cp':'#860720',   
            'heat_pump_cp_lt':"#5E0786",     
            'power_line':'#6783E3',
            'heat_line': '#FF0000',
            'gas_line': '#808080',
            'wood_line': '#6e4500',
            'wet_biomass_line': '#024200',
            'heat_demand_manual': "#B62929",
            'waste_heat': '#918686',
            'waste_heat_low_temperature': "#9BBAC9",
            'deep_geothermal': '#c56019',
	    'flexibility_vs': '#FF0000',
            }
        
        techs_dict = {}
        
        # Add demands: # !!! ADD THESE TO DEMAND CLASS?
        # ===========
        techs_dict['demand_electricity_baseline'] = {
            'essentials':{
                'name':'Electrical Demand Household',
                'color':colors['demand_electricity'],
                'parent':'demand',
                'carrier':'electricity'
                },
            }
        
        if self.ev_flex_flag:
            
            techs_dict['demand_electricity_ev_pd'] = {
                'essentials':{
                    'name':'Electrical Demand EV - lower bound',
                    'color':colors['demand_electricity'],
                    'parent':'demand',
                    'carrier':'electricity'
                    },
                'constraints':{
                    'force_resource': True,
                    }
                }
            techs_dict['demand_electricity_ev_delta'] = { # Difference between upper and lower bound
                'essentials':{
                    'name':'Electrical Demand EV - delta',
                    'color':colors['demand_electricity'],
                    'parent':'demand',
                    'carrier':'electricity'
                    },
                'constraints':{
                    'force_resource': False,
                    }                
                }
            
            # Virtual variable to quantify flexibility from EV:
            techs_dict['flexibility_ev'] = {
                'essentials':{
                    'name':'EV Flexibility',
                    'color':colors['demand_electricity'],
                    'parent':'supply',
                    'carrier':'flexible_electricity',
                    },
                'constraints':{
                    'force_resource':False,
                    'energy_prod':True,
                    'export_carrier': 'flexible_electricity',
                    },
                'costs':{
                    'monetary':{
                        'om_con':0.0,
                        'interest_rate':0.0
                        },
                    'emissions_co2':{
                        'om_prod':0.0
                        }
                    }
                }
            
        else:
            techs_dict['demand_electricity_ev'] = {
                'essentials':{
                    'name':'Electrical Demand Electric Vehicles',
                    'color':colors['demand_electricity'],
                    'parent':'demand',
                    'carrier':'electricity'
                    },
                'constraints':{
                    'force_resource': True,
                    }
                }
        
        techs_dict['demand_heat'] = {
            'essentials':{
                'name':'Heat Demand',
                'color':colors['demand_heat'],
                'parent':'demand',
                'carrier':'heat'
                }
            }
        
        # Add Supplies:
	    # ============        
        techs_dict = self.supply.create_supply_dict_wet_biomass(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
        techs_dict = self.supply.create_supply_dict_wood(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
        techs_dict = self.supply.create_supply_dict_oil(
            techs_dict, 
            color = colors['oil_supply'], 
            energy_scaling_factor = self.energy_scaling_factor
            )
        techs_dict = self.supply.create_supply_dict_gas(
            techs_dict, 
            color = colors['gas_supply'],
            energy_scaling_factor = self.energy_scaling_factor
            )
        techs_dict = self.supply.create_supply_dict_wood_import(techs_dict,
                                                                energy_scaling_factor = self.energy_scaling_factor)
        
        if 'waste_to_energy' in self.tech_list:
            # resource_msw = self.tech_waste_to_energy.get_annual_msw_supply_kWh()
            techs_dict = self.supply.create_supply_dict_msw(
                techs_dict,
                color=colors['waste_to_energy'],
                energy_scaling_factor = self.energy_scaling_factor
                # resource=resource_msw
                )
            self.tech_list_old.append('msw_supply')
        
        self.tech_list_old.append('oil_supply')
        self.tech_list_new.append('oil_supply')
        self.tech_list_old.append('gas_supply')
        self.tech_list_new.append('gas_supply')
        self.tech_list_old.append('wood_supply_import')
        self.tech_list_new.append('wood_supply_import')
        
        # Add flexibility from building inertia:
        # =====================================
        # flex_label
        if self.building_inertia_flex_flag:
            techs_dict = self.building_inertia_flex.create_techs_dict(
                techs_dict=techs_dict,
                color=colors['flexibility_vs'],
                energy_scaling_factor=self.energy_scaling_factor
                )
        
        # Add user-selected techologies:
        # =============================
        if 'heat_pump' in self.tech_list:
            energy_cap_zero_capex, cap_one_to_one_replacement, cap_new = self.tech_heat_pump.get_replacement_caps()

            techs_dict, additional_techs_label = self.tech_heat_pump.create_techs_dict(
                techs_dict, 
                header = 'heat_pump_old', 
                name = 'Heat Pump Old', 
                color = colors['heat_pump'],
                energy_cap = energy_cap_zero_capex,
                create_tesdc_hp_hub = True,
                capex_level = 'zero',
                energy_scaling_factor = self.energy_scaling_factor)

            techs_dict, _ = self.tech_heat_pump.create_techs_dict(
                techs_dict, 
                header = 'heat_pump_one_to_one_replacement', 
                name = 'Heat Pump One-to-One-Replacement', 
                color = colors['heat_pump'],
                energy_cap = cap_one_to_one_replacement,
                capex_level = 'one-to-one-replacement',
                energy_scaling_factor = self.energy_scaling_factor)                
            self.tech_list_old.append('heat_pump_one_to_one_replacement')

            
            techs_dict, _ = self.tech_heat_pump.create_techs_dict(
                techs_dict, 
                header = 'heat_pump_new', 
                name = 'Heat Pump New', 
                color = colors['heat_pump'],
                energy_cap = cap_new,
                energy_scaling_factor = self.energy_scaling_factor
                )
                        
            self.tech_list_old.append('heat_pump_old')
            self.tech_list_old = self.tech_list_old + additional_techs_label
            self.tech_list_new.append('heat_pump_new')

        if 'electric_heater' in self.tech_list:
            energy_cap_eh, needs_replacement, _ = self.tech_electric_heater.get_replacement_caps()
        
            techs_dict = self.tech_electric_heater.create_techs_dict(
                    techs_dict, 
                    header = 'electric_heater_old', 
                    name = 'Electric Heater Old', 
                    color = colors['electric_heater'],
                    energy_cap = energy_cap_eh,
                    capex_0 = True,
                    energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_old.append('electric_heater_old')
           
        if 'oil_boiler' in self.tech_list:

            energy_cap_zero_capex, cap_one_to_one_replacement, cap_new = self.tech_oil_boiler.get_replacement_caps()

            techs_dict = self.tech_oil_boiler.create_techs_dict(
                techs_dict, 
                header = 'oil_boiler_old', 
                name = 'Oil Boiler Old', 
                color = colors['oil_boiler'],
                energy_cap = energy_cap_zero_capex,
                capex_level = 'zero',
                energy_scaling_factor = self.energy_scaling_factor)
            
            techs_dict = self.tech_oil_boiler.create_techs_dict(
                techs_dict, 
                header = 'oil_boiler_one_to_one_replacement', 
                name = 'Oil Boiler One-to-One-Replacement', 
                color = colors['oil_boiler'],
                energy_cap = cap_one_to_one_replacement,
                capex_level = 'one-to-one-replacement',
                energy_scaling_factor = self.energy_scaling_factor)                
            self.tech_list_old.append('oil_boiler_one_to_one_replacement')
            
            techs_dict = self.tech_oil_boiler.create_techs_dict(
                techs_dict, 
                header = 'oil_boiler_new', 
                name = 'Oil Boiler New', 
                color = colors['oil_boiler'],
                energy_cap = cap_new,
                capex_level = 'full',
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('oil_boiler_old')
            self.tech_list_new.append('oil_boiler_new')
                 
        if 'gas_boiler' in self.tech_list:

            energy_cap_zero_capex, cap_one_to_one_replacement, cap_new = self.tech_gas_boiler.get_replacement_caps()

            techs_dict = self.tech_gas_boiler.create_techs_dict(
                techs_dict, 
                header = 'gas_boiler_old', 
                name = 'Gas Boiler Old', 
                color = colors['gas_boiler'],
                energy_cap = energy_cap_zero_capex,
                capex_level = 'zero',
                energy_scaling_factor = self.energy_scaling_factor
                )

            techs_dict = self.tech_gas_boiler.create_techs_dict(
                techs_dict, 
                header = 'gas_boiler_one_to_one_replacement', 
                name = 'Gas Boiler One-to-One-Replacement', 
                color = colors['gas_boiler'],
                energy_cap = cap_one_to_one_replacement,
                capex_level = 'one-to-one-replacement',
                energy_scaling_factor = self.energy_scaling_factor
                )                
            self.tech_list_old.append('gas_boiler_one_to_one_replacement')
            
            techs_dict = self.tech_gas_boiler.create_techs_dict(
                techs_dict, 
                header = 'gas_boiler_new', 
                name = 'Gas Boiler New', 
                color = colors['gas_boiler'],
                energy_cap = cap_new,
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('gas_boiler_old')
            self.tech_list_new.append('gas_boiler_new')
           
        if 'wood_boiler' in self.tech_list:
            
            energy_cap_zero_capex, cap_one_to_one_replacement, cap_new = self.tech_wood_boiler.get_replacement_caps()

            techs_dict = self.tech_wood_boiler.create_techs_dict(
                techs_dict, 
                header = 'wood_boiler_old', 
                name = 'Wood Boiler Old', 
                color = colors['wood_boiler'],
                energy_cap = energy_cap_zero_capex,
                capex_level = 'zero',
                energy_scaling_factor = self.energy_scaling_factor
                )

            techs_dict = self.tech_wood_boiler.create_techs_dict(
                techs_dict, 
                header = 'wood_boiler_one_to_one_replacement', 
                name = 'Wood Boiler One-to-One-Replacement', 
                color = colors['wood_boiler'],
                energy_cap = cap_one_to_one_replacement,
                capex_level = 'one-to-one-replacement',
                energy_scaling_factor = self.energy_scaling_factor
                )                
            self.tech_list_old.append('wood_boiler_one_to_one_replacement')
            
            techs_dict = self.tech_wood_boiler.create_techs_dict(
                techs_dict, 
                header = 'wood_boiler_new', 
                name = 'Wood Boiler New', 
                color = colors['wood_boiler'],
                energy_cap = cap_new,
                capex_level = 'full',
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('wood_boiler_old')
            self.tech_list_new.append('wood_boiler_new')
             
        if 'district_heating' in self.tech_list:
            techs_dict, dh_techs_label_list =\
                self.tech_district_heating.create_techs_dict(
                    techs_dict,
                    color=colors['district_heating'],
                    energy_scaling_factor = self.energy_scaling_factor
                    )
            
            self.tech_list_old = self.tech_list_old + dh_techs_label_list
            
        # if 'solar_thermal' in self.tech_list:            
        #     energy_cap_old = self.tech_solar_thermal.get_v_h().max()
            
        #     techs_dict = self.tech_solar_thermal.create_techs_dict(techs_dict,
        #                           header = 'solar_thermal_old',
        #                           name = 'Solar Thermal Old', 
        #                           color = colors['solar_thermal'], 
        #                           resource = 'df=solar_th_resource_old:v_h_solar_th',
        #                           energy_cap = energy_cap_old,
        #                           capex_0 = True
        #                           )
            
        #     techs_dict = self.tech_solar_thermal.create_techs_dict(techs_dict,
        #                           header = 'solar_thermal_new',
        #                           name = 'Solar Thermal New', 
        #                           color = colors['solar_thermal'], 
        #                           resource = 'df=solar_th_resource_new:v_h_solar_th',
        #                           energy_cap = 'inf',
        #                           )
            
        #     self.tech_list_old.append('solar_thermal_old')
        #     self.tech_list_new.append('solar_thermal_new')
            
        # if 'solar_pv' in self.tech_list:            
        #     energy_cap_old = self.tech_solar_pv.get_v_e().max()
            
        #     techs_dict = self.tech_solar_pv.create_techs_dict(techs_dict,
        #                           header = 'solar_pv_old',
        #                           name = 'Solar PV Old', 
        #                           color = colors['solar_pv'], 
        #                           resource = 'df=pv_resource_old:v_e_pv',
        #                           energy_cap = energy_cap_old,
        #                           capex_0 = True
        #                           )
            
        #     # Force deployment of currently installed systems:
        #     techs_dict['solar_pv_old']['constraints.energy_cap_equals'] =\
        #         energy_cap_old
            
        #     self.tech_list_old.append('solar_pv_old')
            
        #     if self.tech_solar_pv.get_only_use_installed():
        #         pass
        #     else:      
        #         techs_dict = self.tech_solar_pv.create_techs_dict(techs_dict,
        #                               header = 'solar_pv_new',
        #                               name = 'Solar PV New',
        #                               color = colors['solar_pv'],
        #                               resource = 'df=pv_resource_new:v_e_pv',
        #                               energy_cap = 'inf',
        #                               )
                
        #         self.tech_list_new.append('solar_pv_new')

        if 'solar_pvrooftop' in self.tech_list:
            
            # print(self.tech_solar_pvrooftop.get_num_installations())

            techs_dict, headers = self.tech_solar_pvrooftop.create_techs_dict(techs_dict,
                                                                              color = colors['solar_pv'],
                                                                              resources = [
                                                                                  'df='+'pvrooftop_resource'+':'+'v_e_pvrooftop_'+str(i) 
                                                                                  for i in range(self.tech_solar_pvrooftop.get_num_installations())],
                                                                              energy_scaling_factor = self.energy_scaling_factor
                                                                              )
            
            pvrooftop_headers = headers
        else:
            pvrooftop_headers = None

        if 'solarthermal_rooftop' in self.tech_list:
            
            # print(self.tech_solarthermal_rooftop.get_num_installations())

            techs_dict, headers = self.tech_solarthermal_rooftop.create_techs_dict(techs_dict, 
                                                                                   color = colors['solar_thermal'],
                                                                                   resources = [
                                                                                    'df='+'solarthermalrooftop_resource'+':'+'v_h_solarthermalrooftop_'+str(i) 
                                                                                    for i in range(self.tech_solarthermal_rooftop.get_num_installations())], 
                                                                                  energy_scaling_factor = self.energy_scaling_factor
                                                                              )
            
            solarthermal_rooftop_headers = headers
        else:
            solarthermal_rooftop_headers = None

        # Rooftop PV and solar thermal share the roof (available_area) of the
        # locations 'solar_pvrooftop_installation_<i>', also if only one of them is deployed:
        if pvrooftop_headers is not None or solarthermal_rooftop_headers is not None:
            num_rooftop_locs = len(pvrooftop_headers if pvrooftop_headers is not None else solarthermal_rooftop_headers)
            self.solar_locs.append(['solar_pvrooftop_installation_'+str(i) for i in range(num_rooftop_locs)])
            self.tech_list_pv.append(pvrooftop_headers)
            self.tech_list_solarthermal.append(solarthermal_rooftop_headers)

        if 'solar_pvalpine' in self.tech_list:
            
            print(self.tech_solar_pvalpine.get_num_installations())

            techs_dict, headers = self.tech_solar_pvalpine.create_techs_dict(techs_dict,
                                                                              color = colors['solar_pv'],
                                                                              resources = [
                                                                                  'df='+'pvalpine_resource'+':'+'v_e_pvalpine_'+str(i) 
                                                                                  for i in range(self.tech_solar_pvalpine.get_num_installations())],
                                                                              energy_scaling_factor = self.energy_scaling_factor
                                                                              )
            
            self.solar_locs.append(headers)
            self.tech_list_pv.append(headers)
            self.tech_list_solarthermal.append(None)

        if 'wind_power' in self.tech_list:
            
            techs_dict = self.tech_wind_power.create_techs_dict_unit(
                techs_dict,
                colors['wind_power'],
                energy_scaling_factor = self.energy_scaling_factor
                )

            techs_dict = self.tech_wind_power.create_techs_dict(
                techs_dict = techs_dict,
                header = 'wind_power_old',
                name = 'Wind Power Old',
                color = colors['wind_power'],
                export_cost=0, # subsidy for feed-in; used to prefer wind over hydro
                capex_0 = True,
                energy_scaling_factor = self.energy_scaling_factor
                
                )
            
            techs_dict = self.tech_wind_power.create_techs_dict(
                techs_dict = techs_dict,
                header = 'wind_power_new',
                name = 'Wind Power New',
                color = colors['wind_power'],
                export_cost=0.0,
                energy_scaling_factor = self.energy_scaling_factor
                )                

            self.tech_list_old.append('wind_power_old')
            self.tech_list_new.append('wind_power_new')
            
        if 'hydro_power' in self.tech_list:
            energy_cap, _ , _ = self.tech_hydro_power.get_replacement_caps()
            
            techs_dict = self.tech_hydro_power.create_techs_dict(
                techs_dict=techs_dict,
                header = 'hydro_power',
                name = 'Hydro Power',
                color = colors['hydro_power'],
                resource = 'df=hydro_resource:v_e_hydro',
                energy_cap = energy_cap,
                capex_0 = True,
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            # Force deployment of currently installed systems:
            techs_dict['hydro_power']['constraints.energy_cap_equals'] =\
                energy_cap / self.energy_scaling_factor
            
            self.tech_list_old.append('hydro_power')
            
        if 'grid_supply' in self.tech_list:
            techs_dict = self.tech_grid_supply.create_techs_dict(
                techs_dict,
                colors['grid_supply'],
                resource_tariff_timeseries = "df=grid_supply:tariff_timeseries",
                resource_co2_intensity_timeseries = "df=grid_supply:co2_intensity_timeseries",
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_grid_connection.append('grid_supply')

        if 'national_generation' in self.tech_list:
            techs_dict, self.tech_list_national = self.tech_national_generation.create_techs_dict(
                techs_dict,
                colors['national_generation'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            # National generation is supplied via the grid connection:
            self.tech_list_grid_connection += self.tech_list_national

        if 'grid_export' in self.tech_list:
            techs_dict = self.tech_grid_export.create_techs_dict(
                techs_dict,
                colors['grid_export'],
                resource_tariff_timeseries = "df=grid_export:tariff_timeseries",
                resource_co2_intensity_timeseries = "df=grid_export:co2_intensity_timeseries",
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_grid_connection.append('grid_export')

            # One exit per technology with own feed-in tariff; its export is
            # limited to the technology's generation (custom constraint):
            for tech in self.grid_export_techs:
                techs_dict = self.tech_grid_export.create_techs_dict(
                    techs_dict,
                    colors['grid_export'],
                    resource_tariff_timeseries = f"df=grid_export:tariff_timeseries_{tech}",
                    resource_co2_intensity_timeseries = "df=grid_export:co2_intensity_timeseries",
                    energy_scaling_factor = self.energy_scaling_factor,
                    header = f'grid_export_{tech}',
                    name = f'Grid Export {tech}'
                    )
                self.tech_list_grid_connection.append(f'grid_export_{tech}')

        if 'tes' in self.tech_list:
            techs_dict, tes_techs_label_list = self.tech_tes.create_techs_dict(
                techs_dict,
                colors['tes'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old = self.tech_list_old + tes_techs_label_list

        if 'tes_sites' in self.tech_list:
            techs_dict, tes_sites_techs_label_list = self.tech_tes_sites.create_techs_dict(
                techs_dict,
                colors['tes'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old = self.tech_list_old + tes_sites_techs_label_list

        if 'tes_decentralised' in self.tech_list:
            techs_dict, tesdc_techs_label_list = self.tech_tes_decentralised.create_techs_dict(
                techs_dict,
                colors['tes_decentralised'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old = self.tech_list_old + tesdc_techs_label_list
             
        if 'bes' in self.tech_list:
            techs_dict = self.tech_bes.create_techs_dict(
                techs_dict,
                colors['bes'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            self.tech_list_old.append('bes')
        
        if 'pile_of_berries' in self.tech_list:
            techs_dict = self.tech_pile_of_berries.create_techs_dict(
                techs_dict
                )
            self.tech_list_old.append('pile_of_berries')

        if 'gtes' in self.tech_list:
            techs_dict = self.tech_gtes.create_techs_dict(
                techs_dict,
                colors['gtes'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            self.tech_list_old.append('gtes')

        if 'ws' in self.tech_list:
            techs_dict = self.tech_ws.create_techs_dict(
                techs_dict,
                colors['ws'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            self.tech_list_old.append('ws')


        if 'hes' in self.tech_list:
            techs_dict = self.tech_hes.create_techs_dict(
                techs_dict,
                colors['hes'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            self.tech_list_new.append('hes')

        if 'hydrothermal_gasification' in self.tech_list:
            techs_dict = self.tech_hydrothermal_gasification.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('hydrothermal_gasification')
        
        if 'anaerobic_digestion_upgrade' in self.tech_list:
            techs_dict = self.tech_anaerobic_digestion_upgrade.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('anaerobic_digestion_upgrade')
            
        if 'anaerobic_digestion_upgrade_hydrogen' in self.tech_list:
            techs_dict = self.tech_anaerobic_digestion_upgrade_hydrogen.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('anaerobic_digestion_upgrade_hydrogen')
            
        if 'anaerobic_digestion_chp' in self.tech_list:
            techs_dict = self.tech_anaerobic_digestion_chp.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('anaerobic_digestion_chp')
        
        if 'wood_gasification_upgrade' in self.tech_list:
            techs_dict = self.tech_wood_gasification_upgrade.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('wood_gasification_upgrade')
            
        if 'wood_gasification_upgrade_hydrogen' in self.tech_list:
            techs_dict = self.tech_wood_gasification_upgrade_hydrogen.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('wood_gasification_upgrade_hydrogen')
            
        if 'wood_gasification_chp' in self.tech_list:
            techs_dict = self.tech_wood_gasification_chp.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('wood_gasification_chp')
            
        if 'hydrogen_production' in self.tech_list:
            techs_dict = self.tech_hydrogen_production.generate_tech_dict(techs_dict, energy_scaling_factor = self.energy_scaling_factor)
            
            self.tech_list_new.append('hydrogen_production')

        if any(t in self.tech_list for t in C.BIOMASS_HEAT_TECHS):
            # Heat co-produced by biomass technologies (fixed carrier ratio) that
            # district heating cannot take is curtailed (exported out of the system):
            techs_dict['heat_biomass_curtailment'] = {
                'essentials':{
                    'name':'Curtailment of biomass heat',
                    'color':colors['demand_heat'],
                    'parent':'conversion',
                    'carrier_in':'heat_biomass',
                    'carrier_out':'heat_biomass_curtailed',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0,
                    'export_carrier':'heat_biomass_curtailed',
                    'lifetime':1,
                    },
                'costs':{
                    'monetary':{
                        'om_con':0.0,
                        'interest_rate':0.0,
                        },
                    }
                }

            self.tech_list_new.append('heat_biomass_curtailment')
            
        if 'chp_gt' in self.tech_list:            
            techs_dict = self.tech_chp_gt.create_techs_dict(
                techs_dict=techs_dict,
                header='chp_gt_new',
                name='CHP Gas Turbine New',
                color=colors['chp_gt'],
                energy_scaling_factor = self.energy_scaling_factor
                )            
            
            self.tech_list_old.append('chp_gt_new')
            
        if 'gas_turbine_cp' in self.tech_list:
            techs_dict = self.tech_gas_turbine_cp.create_techs_dict(
                techs_dict=techs_dict,
                header='gas_turbine_cp_exist',
                name='Gas Turbine (central plant)',
                color=colors['gas_turbine_cp'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('gas_turbine_cp_exist')
            
        if 'steam_turbine' in self.tech_list:
            techs_dict = self.tech_steam_turbine.create_techs_dict(
                techs_dict=techs_dict,
                header='steam_turbine_exist',
                name='Steam Turbine',
                color=colors['steam_turbine'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('steam_turbine_exist')
            
        if 'wood_boiler_sg' in self.tech_list:
            techs_dict = self.tech_wood_boiler_sg.create_techs_dict(
                techs_dict=techs_dict,
                header='wood_boiler_sg_exist',
                name='Wood boiler (steam generator)',
                color=colors['wood_boiler_sg'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('wood_boiler_sg_exist')
            
        if 'waste_to_energy' in self.tech_list:
            techs_dict = self.tech_waste_to_energy.create_techs_dict(
                techs_dict=techs_dict,
                header='waste_to_energy_exist',
                name='Waste-to-Energy',
                color=colors['waste_to_energy'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('waste_to_energy_exist')
            
        if self.heat_pump_cp_deployed:
            for k in self.tech_heat_pump_cp.keys():
                techs_dict = self.tech_heat_pump_cp[k].create_techs_dict(
                    techs_dict=techs_dict,
                    header=k+'_exist',
                    name='Heat pump (central plant)',
                    color=colors['heat_pump_cp'],
                    energy_scaling_factor = self.energy_scaling_factor
                    )
                
                self.tech_list_old.append(k+'_exist')

        
        if 'heat_pump_cp_lt' in self.tech_list:
            techs_dict = self.tech_heat_pump_cp_lt.create_techs_dict(
                techs_dict=techs_dict,
                header='heat_pump_cp_lt_exist',
                name='Heat pump (central plant, from low temperature heat)',
                color=colors['heat_pump_cp_lt'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('heat_pump_cp_lt_exist')

        if 'oil_boiler_cp' in self.tech_list:
            techs_dict = self.tech_oil_boiler_cp.create_techs_dict(
                techs_dict=techs_dict,
                header='oil_boiler_cp_exist',
                name='Oil boiler (central plant)',
                color=colors['oil_boiler_cp'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('oil_boiler_cp_exist')
 
        if 'electric_heater_cp' in self.tech_list:
            techs_dict = self.tech_electric_heater_cp.create_techs_dict(
                techs_dict=techs_dict,
                header='electric_heater_cp_exist',
                name='Electric Heater (central plant)',
                color=colors['electric_heater_cp'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('electric_heater_cp_exist')

        if 'wood_boiler_cp' in self.tech_list:
            techs_dict = self.tech_wood_boiler_cp.create_techs_dict(
                techs_dict=techs_dict,
                header='wood_boiler_cp_exist',
                name='Wood boiler (central plant)',
                color=colors['wood_boiler_cp'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('wood_boiler_cp_exist')

        if 'deep_geothermal' in self.tech_list:
            techs_dict = self.tech_deep_geothermal.create_techs_dict(
                techs_dict=techs_dict,
                header='deep_geothermal_exists',
                name='Deep Geothermal',
                color=colors['deep_geothermal'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('deep_geothermal_exists')

        if 'heat_demand_manual' in self.tech_list:
            techs_dict = self.tech_heat_demand_manual.create_techs_dict(
                techs_dict=techs_dict,
                header='heat_demand_manual_exists',
                name='Heat demand manual (sink)',
                color=colors['heat_demand_manual'],
                resource="df=heat_demand_manual:d_h_m",
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('heat_demand_manual_exists')



        if 'waste_heat' in self.tech_list:
            techs_dict = self.tech_waste_heat.create_techs_dict(
                techs_dict=techs_dict,
                header='waste_heat_exists',
                name='Waste heat (source)',
                color=colors['waste_heat'],
                resources=["df=waste_heat:v_h_wh_"+str(i) for i in range(self.tech_waste_heat.number_of_instances)],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            for i in range(self.tech_waste_heat.number_of_instances):
                self.tech_list_old.append('waste_heat_exists_'+str(i))

        if 'waste_heat_low_temperature' in self.tech_list:
            techs_dict = self.tech_waste_heat_low_temperature.create_techs_dict(
                techs_dict=techs_dict,
                header='waste_heat_low_temperature_exists',
                name='Waste heat (source at low temperature)',
                color=colors['waste_heat_low_temperature'],
                resources=["df=waste_heat_low_temperature:v_hlt_whlt_"+str(i) for i in range(self.tech_waste_heat_low_temperature.number_of_instances)],
                energy_scaling_factor = self.energy_scaling_factor
                )
            for i in range(self.tech_waste_heat_low_temperature.number_of_instances):
                self.tech_list_old.append('waste_heat_low_temperature_exists_'+str(i))

        if 'gas_boiler_cp' in self.tech_list:
            techs_dict = self.tech_gas_boiler_cp.create_techs_dict(
                techs_dict=techs_dict,
                header='gas_boiler_cp_exist',
                name='Gas boiler (central plant)',
                color=colors['gas_boiler_cp'],
                energy_scaling_factor = self.energy_scaling_factor
                )
            
            self.tech_list_old.append('gas_boiler_cp_exist')

        # Add connections (i.e. transmission lines):
        techs_dict = self.__techs_dict_add_power_line(techs_dict, colors)
        techs_dict = self.__techs_dict_add_heat_line(techs_dict, colors)
        techs_dict = self.__techs_dict_add_heat_biomass_line(techs_dict, colors)
        techs_dict = self.__techs_dict_add_hp_heat_line(techs_dict, colors)
        techs_dict = self.__techs_dict_add_gas_line(techs_dict, colors)
        techs_dict = self.__techs_dict_add_wood_line(techs_dict, colors)
        techs_dict = self.__techs_dict_add_wet_biomass_line(techs_dict, colors)
   
        return techs_dict
        
    def __create_location_dict(self):
        
        # Techs with separate locations:
        tech_locs = ['wind_power_old', 'wind_power_new']#, 'solar_thermal_old', 'solar_pv_old']
        
        # Dictionary to be populated for main location X1:
        loc_dict = {
            'X1':{
                'techs':{
                    'demand_electricity_baseline':{},
                    # 'demand_electricity_ev':{},
                    'demand_heat':{}
                    },
                # 'available_area': 1, # used for "resources competition" between pv and solar thermal; a virtual value of 1 is used.
                'coordinates':{} 
                },
            'Grid_Connection_Node':{
                'techs':{
                    },
                'coordinates':{
                  'lat': 0,
                  'lon': 0
                } 
                },

            'New_Techs':{
                'techs':{},
                # 'available_area': self.available_area_scaling, # used for "resources competition" between pv and solar thermal; a virtual value of 1 is used.
                'coordinates':{
                  'lat': 5,
                  'lon': 5
                  }
                },
            'Limited_Supplies':{
                'techs':{
                    'wet_biomass_supply':{},
                    'wood_supply':{}
                    },
                'coordinates':{
                    'lat': 6,
                    'lon':6
                    }
                }
                    }
        
        if self.ev_flex_flag:
            
            loc_dict['X1']['techs']['demand_electricity_ev_pd'] = {}
            loc_dict['X1']['techs']['demand_electricity_ev_delta'] = {}
            loc_dict['X1']['techs']['flexibility_ev'] = {}

        else:
            loc_dict['X1']['techs']['demand_electricity_ev'] = {}
            
        # flex_label
        if self.building_inertia_flex_flag:

            flex_systems = self.building_inertia_flex.get_flex_systems()
            
            for key, acr in flex_systems.items():
                # key: full tech name (e.g., 'heat_pump', 'district_heating')
                # acr: acronym (e.g., 'hp', 'dh')
                loc_dict['X1']['techs'][f'virtual_storage_flex_{acr}'] = {}
                loc_dict['X1']['techs'][f'virtual_storage_drain_{acr}'] = {}
                loc_dict['X1']['techs'][f'conv_{acr}_vs'] = {}
                
        if len(self.solar_locs) > 0:
            for i in range(len(self.solar_locs)):
                for j in range(len(self.solar_locs[i])):
                    loc_dict[self.solar_locs[i][j]] = {
                        'techs': {},
                        'available_area': self.available_area_scaling,
                        'coordinates':{
                            'lat': 10+i,
                            'lon': j
                            }
                    }

        # ---------------------------------------------------------------------
        # Populate loc_dict for main location X1:
        for tech in self.tech_list_old:
            if tech in tech_locs:
                # This tech will have a separate location
                pass
            else:
                loc_dict['X1']['techs'][tech] = None
        for tech in self.tech_list_grid_connection:
            if tech in tech_locs:
                # This tech will have a separate location
                pass
            else:
                loc_dict['Grid_Connection_Node']['techs'][tech] = None

        for tech in self.tech_list_new:
            if tech in tech_locs:
                # This tech will have a separate location
                pass
            else:
                loc_dict['New_Techs']['techs'][tech] = None

        for i in range(len(self.solar_locs)):

            locs = self.solar_locs[i]

            for j in range(len(locs)):

                loc = locs[j]

                if self.tech_list_pv[i] != None:
                    tech = self.tech_list_pv[i][j]
                    loc_dict[loc]['techs'][tech+"_occupied"] = None
                    loc_dict[loc]['techs'][tech+"_unoccupied"] = None

                if self.tech_list_solarthermal[i] != None:
                    tech_thermal = self.tech_list_solarthermal[i][j]
                    loc_dict[loc]['techs'][tech_thermal+"_occupied"] = None
                    loc_dict[loc]['techs'][tech_thermal+"_unoccupied"] = None



        # Update loc_dict with timeseries
        # loc_dict['X1']['techs']['demand_electricity']['constraints.resource'] =\
        #     'df=demand_power:d_e_baseline'
        loc_dict['X1']['techs']['demand_electricity_baseline']['constraints.resource'] =\
            'df=demand_power_baseline:d_e_baseline'
        
        # Electric vehicles:
        if self.ev_flex_flag:
            
            # There is a lower bound (pd) that must be fulfilled and a max. upper bound (pd + delta):
            loc_dict['X1']['techs']['demand_electricity_ev_pd']['constraints.resource'] =\
                'df=demand_power_ev_pd:d_e_ev_pd'
            loc_dict['X1']['techs']['demand_electricity_ev_delta']['constraints.resource'] =\
                'df=demand_power_ev_delta:d_e_ev_delta'
            # Virtual resource to quantify flexibility
            loc_dict['X1']['techs']['flexibility_ev']['constraints.resource'] =\
                'inf'

        else:
            # Fixed charging profile:
            loc_dict['X1']['techs']['demand_electricity_ev']['constraints.resource'] =\
                'df=demand_power_ev:d_e_ev'
                
        loc_dict['X1']['techs']['demand_heat']['constraints.resource'] =\
            'df=demand_heat:d_h'
            
        # if self.building_inertia_flex_flag:
        #     loc_dict['X1']['techs']['demand_heat_gap']['constraints.resource'] =\
        #         'df=demand_heat:d_h'
                
        loc_dict['Limited_Supplies']['techs']['wet_biomass_supply']['constraints.resource'] =\
            'df=wet_biomass_resource:s_wet_bm'
        # Local wood: no hourly limit (wood is storable); the annual budget is
        # set as group constraint 'local_wood_budget'.
        # Update coordinates:
        loc_dict['X1']['coordinates']['lat'] = 1 
        loc_dict['X1']['coordinates']['lon'] = 1
        
        # ---------------------------------------------------------------------
        # Populate loc_dict for currently existing (i.e. "old") tech locations:
        # if 'solar_thermal_old' in self.tech_list_old:
        #     loc_dict['Old_Solar_Thermal']['techs']['solar_thermal_old'] = None
            
        # if 'solar_pv_old' in self.tech_list_old:
        #     loc_dict['Old_Solar_PV']['techs']['solar_pv_old'] = None        
        
        # ---------------------------------------------------------------------
        # Populate loc_dict for wind power locations:
        if 'wind_power' in self.tech_list:
            # Calculate max. capacities:
            tmp_cap_max_input = self.tech_wind_power.get_kWp_max()
            tmp_cap_max_resource_annual =\
                self.tech_wind_power.compute_cap_max_resource_annual()
            tmp_cap_max_resource_winter =\
                self.tech_wind_power.compute_cap_max_resource_winter()
            cap_max_annual = min(tmp_cap_max_input, tmp_cap_max_resource_annual)            
            cap_max_winter = min(tmp_cap_max_input, tmp_cap_max_resource_winter)
            
            # Currently installed capacity
            p_e_wp_kW = self.tech_wind_power.get_p_e_kW()
            
            installed_alloc = self.tech_wind_power.get_installed_allocation()

            if installed_alloc == 'local':
            # The currently installed wind power is considered local:                        
                if p_e_wp_kW <= cap_max_annual:
                    cap_max_installed_annual = p_e_wp_kW
                    cap_max_installed_winter = 0
                    cap_max_new_annual = max(0, cap_max_annual - p_e_wp_kW) # use max() to avoid negative values
                    cap_max_new_winter = cap_max_winter
                elif p_e_wp_kW > cap_max_annual:
                    cap_max_installed_annual = cap_max_annual
                    cap_max_installed_winter = max(0, p_e_wp_kW - cap_max_installed_annual) # use max() to avoid negative values 
                    cap_max_new_annual = 0
                    cap_max_new_winter = max(0, cap_max_winter - cap_max_installed_winter) # use max() to avoid negative values

            elif installed_alloc == 'national':
            # The currently installed wind power is considered national:                
                if p_e_wp_kW <= cap_max_annual:
                    cap_max_installed_annual = 0
                    cap_max_installed_winter = 0
                    cap_max_new_annual = max(0, cap_max_annual - p_e_wp_kW) # use max() to avoid negative values
                    cap_max_new_winter = cap_max_winter
                elif p_e_wp_kW > cap_max_annual:
                    cap_max_installed_annual = 0
                    cap_max_installed_winter = 0
                    cap_max_new_annual = 0
                    cap_max_new_winter = max(0, cap_max_winter - (p_e_wp_kW - cap_max_annual)) # use max() to avoid negative values
            
            # -----------------------------------------------------------------
            # Location for wind power with profile of type 'annual':
            
            # Create dict:
            loc_dict['loc_wp_annual'] = {
                'techs':{
                    'wind_power_old':{},
                    'wind_power_new':{},
                    },
                'coordinates':{}
                }
            # Add resources:
            loc_dict['loc_wp_annual']['techs']['wind_power_old']['constraints.resource'] =\
                'df=wp_resource_annual:v_e_wp'
            loc_dict['loc_wp_annual']['techs']['wind_power_new']['constraints.resource'] =\
                'df=wp_resource_annual:v_e_wp'
            # Add max. capacities:
            # loc_dict['loc_wp_annual']['techs']['wind_power_old']['constraints.energy_cap_max'] =\
            #     cap_max_installed_annual
            loc_dict['loc_wp_annual']['techs']['wind_power_new']['constraints.energy_cap_max'] =\
                cap_max_new_annual / self.energy_scaling_factor
            # Force capacity and resources for currently installed capacities:
            loc_dict['loc_wp_annual']['techs']['wind_power_old']['constraints.force_resource'] =\
                True
            # loc_dict['loc_wp_annual']['techs']['wind_power_old']['constraints.resource_cap_equals'] =\
            #     cap_max_installed_annual
            loc_dict['loc_wp_annual']['techs']['wind_power_old']['constraints.energy_cap_max'] =\
                cap_max_installed_annual / self.energy_scaling_factor
            
            # Update coordinates:
            loc_dict['loc_wp_annual']['coordinates']['lat'] = 3 # ! Add here actual coordinates
            loc_dict['loc_wp_annual']['coordinates']['lon'] = 3
            # Add wind power conversion unit:
            loc_dict['loc_wp_annual']['techs']['wind_power_unit'] = {}
            loc_dict['loc_wp_annual']['techs']['wind_power_unit']['constraints.energy_cap_per_unit'] =\
                cap_max_annual / self.energy_scaling_factor
            
            # -----------------------------------------------------------------
            # Location for wind power with profile of type 'winter':
            
            # Create dict:
            loc_dict['loc_wp_winter'] = {
                'techs':{
                    'wind_power_old':{},
                    'wind_power_new':{}
                    },
                'coordinates':{}
                }
            # Add resources:
            loc_dict['loc_wp_winter']['techs']['wind_power_old']['constraints.resource'] =\
                'df=wp_resource_winter:v_e_wp'
            loc_dict['loc_wp_winter']['techs']['wind_power_new']['constraints.resource'] =\
                'df=wp_resource_winter:v_e_wp'
            # Add max. capacities:
            # loc_dict['loc_wp_winter']['techs']['wind_power_old']['constraints.energy_cap_max'] =\
            #     cap_max_installed_winter
            loc_dict['loc_wp_winter']['techs']['wind_power_new']['constraints.energy_cap_max'] =\
                cap_max_new_winter / self.energy_scaling_factor
            # Force capacity and resources for currently installed capacities:
            loc_dict['loc_wp_winter']['techs']['wind_power_old']['constraints.force_resource'] =\
                True
            # loc_dict['loc_wp_winter']['techs']['wind_power_old']['constraints.resource_cap_equals'] =\
            #     cap_max_installed_winter
            loc_dict['loc_wp_winter']['techs']['wind_power_old']['constraints.energy_cap_max'] =\
                cap_max_installed_winter / self.energy_scaling_factor
            # Update coordinates:
            loc_dict['loc_wp_winter']['coordinates']['lat'] = 2 # ! Add here actual coordinates
            loc_dict['loc_wp_winter']['coordinates']['lon'] = 2
            # Add wind power conversion unit:
            loc_dict['loc_wp_winter']['techs']['wind_power_unit'] = {}
            loc_dict['loc_wp_winter']['techs']['wind_power_unit']['constraints.energy_cap_per_unit'] =\
                cap_max_winter / self.energy_scaling_factor
            
        return loc_dict
    
    def __create_links_dict(self):

        # List of locations to be linked to the main location:
        link_locs = ['New_Techs']
        
        link_locs_power = ['New_Techs']
        
        link_locs_heat = ['New_Techs']

        link_locs_heat_biomass = ['New_Techs']
        
        link_locs_heat_hp = ['New_Techs']
        
        # if 'solar_thermal' in self.tech_list:
        #     link_locs.append('Old_Solar_Thermal')
            
        #     link_locs_heat.append('Old_Solar_Thermal')
        
        # if 'solar_pv' in self.tech_list:
        #     link_locs.append('Old_Solar_PV')
            
        #     link_locs_power.append('Old_Solar_PV')
        
        if 'wind_power' in self.tech_list:
            link_locs.append('loc_wp_winter')
            link_locs.append('loc_wp_annual')
            
            link_locs_power.append('loc_wp_winter')
            link_locs_power.append('loc_wp_annual')
        
        if len(self.solar_locs) > 0:
            for i in range(len(self.solar_locs)):
                for j in range(len(self.solar_locs[i])):
                    link_locs_power.append(self.solar_locs[i][j])

        # Initialise dict:
        links_dict = {}
        
        links_dict[f'X1,Grid_Connection_Node'] = {
            'techs':{}
            }
        links_dict[f'X1,Grid_Connection_Node']['techs']['power_line'] = {
            'constraints':{
                }
            }
        if self.tech_grid_supply._kW_max != 'inf':
            links_dict[f'X1,Grid_Connection_Node']['techs']['power_line']['constraints']['energy_cap_equals'] \
                = self.tech_grid_supply._kW_max / self.energy_scaling_factor

        # Add links:
        for loc in link_locs:
            links_dict[f'X1,{loc}'] = {
                'techs':{}
                }
            
        for loc in link_locs_power:
            links_dict[f'X1,{loc}'] = {
                'techs':{}
            }
            links_dict[f'X1,{loc}']['techs']['power_line'] = {
                'constraints':{
                    # 'energy_cap_equals':1e10
                    }
                }
            links_dict[f'X1,{loc}']['techs']['hp_heat_line'] = {
                'constraints':{
                    # 'energy_cap_equals':1e10
                    }
                }

                
            
        for loc in link_locs_heat:
            links_dict[f'X1,{loc}']['techs']['heat_line'] = {
                'constraints':{
                    # 'energy_cap_equals':1e10
                    }
                }
            
        for loc in link_locs_heat_hp:
            links_dict[f'X1,{loc}']['techs']['hp_heat_line'] = {
                'constraints':{
                    # 'energy_cap_equals':1e10
                    }
                }
        
        for loc in link_locs_heat_biomass:
            links_dict[f'X1,{loc}']['techs']['heat_biomass_line'] = {
                'constraints':{
                    # 'energy_cap_equals':1e10
                    }
                }

            
        # links_dict['X1,New_Techs'] = {
        #     'techs':{
        #         'gas_line':{
        #             'constraints':{
        #                 'energy_cap_equals':1e10
        #                 }
        #             }
        #         }
        #     }
        
        links_dict['X1,New_Techs']['techs']['gas_line'] = {
            'constraints':{
                # 'energy_cap_equals':1e10
                }
            }
        
        
        links_dict['X1,Limited_Supplies'] = {
            'techs':{}
            }
        links_dict['New_Techs,Limited_Supplies'] = {
            'techs':{}
            }
        
        links_dict['X1,Limited_Supplies']['techs']['wood_line'] = {
            'constraints':{
                # 'energy_cap_equals':1e10
                }
            }
        
        links_dict['New_Techs,Limited_Supplies']['techs']['wood_line'] = {
            'constraints':{
                # 'energy_cap_equals':1e10
                }
            }
        
        links_dict['New_Techs,Limited_Supplies']['techs']['wet_biomass_line'] = {
            'constraints':{
                # 'energy_cap_equals':1e10
                }
            }
            
        # links_dict['X1,Limited_Supplies'] = {
        #     'techs':{
        #         'wood_line':{
        #             'constraints':{
        #                 'energy_cap_equals':1e10
        #                 }
        #             }
        #         }
        #     }
        
        # links_dict['New_Techs,Limited_Supplies'] = {
        #     'techs':{
        #         'wood_line':{
        #             'constraints':{
        #                 'energy_cap_equals':1e10
        #                 }
        #             }
        #         }
        #     }
        
        # links_dict['New_Techs,Limited_Supplies'] = {
        #     'techs':{
        #         'wet_biomass_line':{
        #             'constraints':{
        #                 'energy_cap_equals':1e10
        #                 }
        #             }
        #         }
        #     }

        return links_dict

    def __estimate_national_export_big_M(self):
        """
        Return an estimate of the upper bound of the hourly electricity export
        [kWh], used as big-M in the no-export constraint of national generation
        if set to 'auto': twice the sum of the peak values of the electricity
        and heat demand, the local electricity generation potentials, and the
        available national generation. If the bound becomes binding, an error
        is raised after the optimisation
        (see __check_national_generation_results).
        """
        peaks = [
            np.max(self.energy_demand.get_d_e()),
            np.max(self.energy_demand.get_d_h()),
            np.max(self.tech_national_generation.get_v_e_pot_tot()),
            ]
        local_techs = {
            'solar_pvrooftop':'tech_solar_pvrooftop',
            'solar_pvalpine':'tech_solar_pvalpine',
            'wind_power':'tech_wind_power',
            'hydro_power':'tech_hydro_power',
            }
        for tech_name, attr in local_techs.items():
            if tech_name in self.tech_list:
                try:
                    v_e_pot = np.array(getattr(self, attr).get_v_e_pot(), dtype=float)
                except (ValueError, AttributeError):
                    continue # potential not available
                if len(v_e_pot) > 0:
                    peaks.append(np.max(v_e_pot))

        return 2.0*float(np.sum(peaks))

    def __get_grid_export_tech_flows(self, model):
        """
        Return the Calliope flows (loc::tech::carrier) of the export limit of
        each technology with own feed-in tariff (see
        dem_calliope_cc.grid_export_tech_constraints):
            'exit':   carrier_con of its exit grid_export_<tech>
            'prod':   carrier_prod of its electricity generation
            'export': carrier_export (direct export) of its electricity
        """
        backend_model = model._backend_model
        prod_ltcs = list(backend_model.loc_tech_carriers_prod)
        export_ltcs = (
            list(backend_model.loc_tech_carriers_export)
            if hasattr(backend_model, 'loc_tech_carriers_export') else []
            )

        flows = {}
        for tech in self.grid_export_techs:
            def belongs(ltc):
                _, calliope_tech, carrier = str(ltc).split('::')
                return (
                    carrier == 'electricity'
                    and matches_grid_export_tech(tech, calliope_tech)
                    )
            flows[tech] = {
                'exit': f'Grid_Connection_Node::grid_export_{tech}::electricity',
                'prod': [ltc for ltc in prod_ltcs if belongs(ltc)],
                'export': [ltc for ltc in export_ltcs if belongs(ltc)],
                }
            if len(flows[tech]['prod']) == 0:
                warnings.warn(
                    f"grid_export.tech_tariffs.{tech}: the optimisation model "
                    f"contains no electricity generation of {tech}; its exit "
                    "is not used.",
                    UserWarning,
                    stacklevel=2,
                    )
        return flows

    def __get_storages_and_flexibilities(self):
        """
        Return the storages and flexible demands of the optimisation that can
        shift electricity use in time (directly, or via heat pumps, power to
        gas or hydrogen): battery, thermal, gas and hydrogen storages,
        building inertia and EV flexibility. Used for the tariff check (1b)
        of technologies with own feed-in tariff.
        """
        storages = [
            tech for tech in
            ['bes', 'tes', 'tes_decentralised', 'tes_sites', 'gtes', 'hes']
            if tech in self.tech_list
            ]
        if self.building_inertia_flex_flag:
            storages.append('building inertia flexibility')
        if self.ev_flex_flag:
            storages.append('EV flexibility')
        return storages

    def __allocate_grid_export(self):
        """
        Assign the electricity exported through the grid (f_e) to the
        generators, and update their export and local use (v_e_*_exp,
        v_e_*_cons; only v_e_*_cons for C.EXPORT_GENERATORS_OTHER). To be
        called after the generation, the direct export (carrier_export) and the
        grid export of all technologies are updated.

        1. The export through the exit of a technology with own feed-in
           tariff (grid_export -> tech_tariffs) belongs to this technology.
        2. The export through the general exit is split among the generators
           as set in electricity_export_allocation (see
           dem_energy_balance.allocate_export).
        3. The rest is not assigned: export of batteries (they are assumed to
           cover local demand before the generators do), and of generators
           without own export column (C.EXPORT_GENERATORS_OTHER). It is
           stored in f_e_other.

        Does not change the optimisation results (total export, import, costs).
        """
        method = self.scen_techs['electricity_export_allocation']['method']
        merit_order = self.scen_techs['electricity_export_allocation']['merit_order']

        # Generation and direct export of each unit of the generators. The
        # units are named as in Calliope (see matches_grid_export_tech); the
        # occupied and unoccupied part of a roof group are one unit:
        v_e = {}
        v_e_direct = {}
        techs_pv = {}
        if 'solar_pvrooftop' in self.tech_list:
            techs_pv['solar_pvrooftop'] = self.tech_solar_pvrooftop
        if 'solar_pvalpine' in self.tech_list:
            techs_pv['solar_pvalpine'] = self.tech_solar_pvalpine
        for generator, tech in techs_pv.items():
            names = [
                f'{generator}_installation_{i}_occupied'
                for i in range(tech.get_num_installations())
                ]
            v_e[generator] = dict(zip(names, tech.get_v_e_from_installations()))
            v_e_direct[generator] = dict(
                zip(names, tech.get_v_e_exp_direct_from_installations())
                )
        if 'wind_power' in self.tech_list:
            v_e['wind_power'] = {'wind_power_unit': self.tech_wind_power.get_v_e()}
            v_e_direct['wind_power'] = {
                'wind_power_unit': self.tech_wind_power.get_v_e_exp_direct()
                }
        if 'biomass' in self.tech_list:
            v_e['biomass'] = {}
            v_e_direct['biomass'] = {}
            for name in ['anaerobic_digestion_chp', 'wood_gasification_chp']:
                if name in self.tech_list:
                    tech = getattr(self, f'tech_{name}')
                    v_e['biomass'][name] = tech.get_v_e()
                    v_e_direct['biomass'][name] = tech.get_v_e_exp()
        if 'hydro_power' in self.tech_list:
            v_e['hydro_power'] = {'hydro_power': self.tech_hydro_power.get_v_e()}
            v_e_direct['hydro_power'] = {
                'hydro_power': self.tech_hydro_power.get_v_e_exp_direct()
                }
        for generator, name in {
                'chp_gt': 'chp_gt_new',
                'gas_turbine_cp': 'gas_turbine_cp_exist',
                'steam_turbine': 'steam_turbine_exist',
                'waste_to_energy': 'waste_to_energy_exist',
                }.items():
            if generator in self.tech_list:
                # Their export_carrier is heat or steam (no direct export of
                # electricity):
                v_e[generator] = {name: getattr(self, f'tech_{generator}').get_v_e()}
                v_e_direct[generator] = {name: np.zeros(len(v_e[generator][name]))}

        f_e = self.tech_grid_export.get_f_e()
        remaining = { # electricity that can still be exported through the grid
            (generator, name): v_e[generator][name] - v_e_direct[generator][name]
            for generator in v_e for name in v_e[generator]
            }
        share = {unit: np.zeros(len(f_e)) for unit in remaining}

        def assign(units_export):
            for unit, export in units_export.items():
                share[unit] = share[unit] + export
                remaining[unit] = remaining[unit] - export

        def split_among_units(units, export, generator_method):
            assign(dem_energy_balance.allocate_export(
                {unit: remaining[unit] for unit in units},
                export, generator_method, units
                ))

        # 1. Exits of technologies with own feed-in tariff:
        for exit_tech in self.grid_export_techs:
            units = [
                unit for unit in remaining
                if matches_grid_export_tech(exit_tech, unit[1])
                ]
            split_among_units(
                units, self.tech_grid_export.get_f_e_tech(exit_tech), method
                )

        # 2. General exit: split among the generators, then among their units
        # (biomass plants: in proportion to their generation):
        dict_units = {
            generator: [(generator, name) for name in v_e[generator]]
            for generator in v_e
            }
        dict_f_e = dem_energy_balance.allocate_export(
            {
                generator: sum(
                    (np.maximum(remaining[unit], 0.0) for unit in units),
                    np.zeros(len(f_e))
                    )
                for generator, units in dict_units.items()
                },
            self.tech_grid_export.get_f_e_default(),
            method,
            merit_order
            )
        for generator, units in dict_units.items():
            split_among_units(
                units, dict_f_e[generator],
                'pro_rata' if generator == 'biomass' else method
                )

        # Update the technologies:
        f_e_other = f_e.copy()
        for generator in C.EXPORT_GENERATORS:
            if generator not in v_e:
                continue
            units = dict_units[generator]
            direct = [v_e_direct[generator][name] for _, name in units]
            exp = [d + share[unit] for d, unit in zip(direct, units)]
            cons = [v_e[generator][name] - x for (_, name), x in zip(units, exp)]
            for unit in units:
                f_e_other = f_e_other - share[unit]

            if generator in techs_pv:
                techs_pv[generator].update_v_e_cons(cons)
                techs_pv[generator].update_v_e_exp(exp, direct)
                continue

            if generator == 'biomass':
                tech = self.tech_biomass
                for (_, name), x in zip(units, exp):
                    getattr(self, f'tech_{name}').update_v_e_exp(x)
            elif generator == 'wind_power':
                tech = self.tech_wind_power
            else:
                tech = self.tech_hydro_power
            zeros = np.zeros(len(f_e))
            tech.update_v_e_cons(sum(cons, zeros))
            tech.update_v_e_exp(sum(exp, zeros), sum(direct, zeros))

        # Local use of the generators whose export stays in f_e_other (one unit
        # each):
        for generator in C.EXPORT_GENERATORS_OTHER:
            if generator in v_e:
                (unit,) = dict_units[generator]
                getattr(self, f'tech_{generator}').update_v_e_cons(
                    v_e[generator][unit[1]] - share[unit]
                    )

        self.tech_grid_export.update_f_e_other(f_e_other)

    def __check_grid_export_tech_results(self, opt_results, dict_f_e_tech):
        """
        Print a warning if a technology with own feed-in tariff exports
        through its exit while electricity is imported from the grid in the
        same timestep. This pays off only if its tariff is at or above the
        import tariff (see the warning before the optimisation); with
        national generation, it is prevented in the timesteps in which
        national generation is available.

        Parameters
        ----------
        opt_results : xarray
            Results from calliope optimisation.
        dict_f_e_tech : dict of arrays
            Export through the exit of each technology with own tariff [kWh].
        """
        if 'grid_supply' not in self.tech_list:
            return
        m_e = (
            opt_results['carrier_prod'].loc['Grid_Connection_Node::grid_supply::electricity'].values
            * self.energy_scaling_factor
            )
        for tech, f_e in dict_f_e_tech.items():
            overlap = np.minimum(m_e, f_e)
            hours = overlap > C.DIFF_ACC
            n = int(np.sum(hours))
            if n > 0:
                print(
                    f"\nWARNING: {tech} exports at its own feed-in tariff "
                    "(grid_export.tech_tariffs) while electricity is imported "
                    f"from the grid in the same timestep: {n} timesteps, "
                    f"{overlap[hours].sum():.1f} kWh (smaller of export and "
                    "import, summed). Check the tariffs (see "
                    "doc/grid_export_tech_tariffs.md)."
                    )

    def __get_grid_export_ltcs(self):
        """
        Return the loc::tech::carrier entries of all export techs (exits):
        the general exit grid_export and the exits of technologies with own
        feed-in tariff.
        """
        if 'grid_export' not in self.tech_list:
            return []
        return (
            ['Grid_Connection_Node::grid_export::electricity']
            + [f'Grid_Connection_Node::grid_export_{tech}::electricity'
               for tech in self.grid_export_techs]
            )

    def __get_national_export_big_M(self):
        """
        Return the upper bound of the hourly electricity export [kWh] used in
        the no-export constraint of national generation (big-M).
        """
        big_M = self.tech_national_generation.get_export_big_M()
        if big_M != 'auto':
            return float(big_M)
        return self.__estimate_national_export_big_M()

    def __get_national_import_big_M(self):
        """
        Return the upper bound of the hourly grid import [kWh] used in the
        national-before-import constraint (big-M), and whether it is the grid
        connection capacity (grid_supply kW_max). The grid connection capacity
        is used if it is finite (physical bound, may be binding). Otherwise
        ('auto'), the bound is estimated as twice the sum of the peak values
        of the electricity and heat demand (the grid import cannot exceed the
        electricity consumption; the electricity used for heating is at most
        the heat generated). If the estimated bound becomes binding, an error
        is raised after the optimisation (see __check_national_generation_results).
        """
        big_M = self.tech_national_generation.get_import_big_M()
        if big_M != 'auto':
            return float(big_M), False
        if 'grid_supply' in self.tech_list:
            kW_max = self.tech_grid_supply._kW_max
            if kW_max != 'inf' and np.isfinite(float(kW_max)):
                return float(kW_max), True
        big_M = 2.0*(
            np.max(self.energy_demand.get_d_e())
            + np.max(self.energy_demand.get_d_h())
            )
        return float(big_M), False

    def __get_int_feas_tol(self):
        """
        Return the integer feasibility tolerance of the solver: the accepted
        deviation of a binary variable from 0 or 1.
        """
        # .get(): input files without this key use the solver default (1e-5)
        return self.opt_metrics.get('solver_option_IntFeasTol', 1e-5)

    def __get_national_overlap_accepted(self, big_M):
        """
        Return the accepted overlap [kWh per timestep] of two flows that must
        not occur in the same timestep according to a constraint of national
        generation with a binary variable (see
        dem_calliope_cc.national_generation_no_export_constraints and
        national_generation_before_import_constraints).

        The solver accepts a binary variable that deviates from 0 or 1 by up
        to its integer feasibility tolerance. The constraints multiply this
        deviation by big-M or by the available national generation, so that
        an overlap of up to this size is a valid solution for the solver.

        Parameters
        ----------
        big_M : float
            Big-M of the constraint [kWh].

        Returns
        -------
        float
            Accepted overlap [kWh], at least C.DIFF_ACC.
        """
        factor = max(
            big_M,
            np.max(self.tech_national_generation.get_v_e_pot_tot())
            )
        return max(C.DIFF_ACC, float(factor)*self.__get_int_feas_tol())

    def get_national_import_overlap_accepted(self):
        """
        Return the accepted grid import while national generation is curtailed
        [kWh per timestep], for the check in
        dem_energy_balance.electricity_balance_test. C.DIFF_ACC if the
        optimisation has no national-before-import constraint.
        """
        if not hasattr(self, 'national_import_big_M'):
            return C.DIFF_ACC
        return self.__get_national_overlap_accepted(self.national_import_big_M)

    def __check_national_generation_results(self, opt_results):
        """
        Check the optimisation results for the custom constraints of national
        generation:
            - raise an error if the export or grid import reaches the upper
              bound (big-M), i.e. if the bound may restrict the result;
            - print a warning if national generation is used and electricity
              is exported in the same timestep, or if electricity is imported
              from the grid while national generation is curtailed (beyond the
              solver tolerance).
        """
        n_hours = len(self.energy_demand.get_d_e())
        export = np.zeros(n_hours)

        if 'carrier_export' in opt_results:
            arr = opt_results['carrier_export']
            for ltc in arr['loc_tech_carriers_export'].values:
                if str(ltc).split('::')[-1] in dem_calliope_cc.ELECTRICITY_EXPORT_CARRIERS:
                    export += arr.loc[ltc].values*self.energy_scaling_factor
        for ltc in self.__get_grid_export_ltcs():
            export += -opt_results['carrier_con'].loc[ltc].values*self.energy_scaling_factor

        m_e = np.zeros(n_hours)
        if 'grid_supply' in self.tech_list:
            m_e = opt_results['carrier_prod'].loc['Grid_Connection_Node::grid_supply::electricity'].values*self.energy_scaling_factor

        if hasattr(self, 'national_export_big_M') and export.max() >= 0.999*self.national_export_big_M:
            raise RuntimeError(
                "The hourly electricity export reached the upper bound used in "
                "the no-export constraint of national generation "
                f"({self.national_export_big_M:.1f} kWh). The bound may restrict "
                "the result. Increase national_generation -> export_big_M_kWh "
                "and rerun the model."
                )

        if (
                hasattr(self, 'national_import_big_M')
                and not self.national_import_big_M_is_grid_cap
                and m_e.max() >= 0.999*self.national_import_big_M
                ):
            raise RuntimeError(
                "The hourly grid import reached the upper bound used in the "
                "national-before-import constraint of national generation "
                f"({self.national_import_big_M:.1f} kWh). The bound may restrict "
                "the result. Increase national_generation -> import_big_M_kWh "
                "and rerun the model."
                )

        v_e_nat = self.tech_national_generation.get_v_e_tot()
        v_e_nat_curt = self.tech_national_generation.get_v_e_pot_tot() - v_e_nat

        overlap = np.minimum(v_e_nat, export).max()
        overlap_accepted = (
            self.__get_national_overlap_accepted(self.national_export_big_M)
            if hasattr(self, 'national_export_big_M') else C.DIFF_ACC
            )
        if overlap > overlap_accepted:
            print(
                "\nWARNING: National generation is used and electricity is "
                f"exported in the same timestep (max. {overlap:.4f} kWh; "
                f"accepted: {overlap_accepted:.4f} kWh). "
                "This should be prevented by the no-export constraint; check "
                "the solver tolerances (e.g. solver_option_IntFeasTol)."
                )

        overlap = np.minimum(m_e, v_e_nat_curt).max()
        overlap_accepted = self.get_national_import_overlap_accepted()
        if overlap > overlap_accepted:
            print(
                "\nWARNING: Electricity is imported from the grid while national "
                f"generation is curtailed in the same timestep (max. {overlap:.4f} kWh; "
                f"accepted: {overlap_accepted:.4f} kWh). "
                "This should be prevented by the national-before-import "
                "constraint; check the solver tolerances (e.g. "
                "solver_option_IntFeasTol)."
                )

    def __create_run_dict(self):
        
        # Adjust MIPGap if Storage techs are selected (to reduce runtime)
        mipgap_ = self.opt_metrics['solver_option_MIPGap']
        
        if self.opt_metrics['MIPGap_increase']:        
            if mipgap_ >= 0.01:
                pass
            elif ('tes' in self.tech_list 
                  or 'bes' in self.tech_list 
                  or 'gtes' in self.tech_list 
                  or 'hes' in self.tech_list 
                  or 'ws' in self.tech_list 
                  or 'tes_sites' in self.tech_list):
                mipgap_ = 0.01 # MIPGap increased to 1% to reduce optimisation runtime
                print("\nSolver MIPGap increased to 1% because of deployment of "
                      "storage technology. Storage technologies contain MIP "
                      "constraints, increasing the runtime of the "
                      "optimisation.\n")
        
        run_dict = {
            'mode':'plan',
            'solver':self.opt_metrics['solver'],
            'ensure_feasibility':True,
            # 'cyclic_storage':'true', # If uncommented, 'storage_initial' in bes and tes is not working; cycling constraint is activated by default
            'bigM':self.opt_metrics['bigM_value'],
            'objective_options':{
                'cost_class': {
                    'monetary':self.opt_metrics['objective_monetary'],
                    'emissions_co2':self.opt_metrics['objective_co2']
                    }
                },
            'solver_options':{ # Gurobi options: https://docs.gurobi.com/projects/optimizer/en/current/reference/parameters.html#timelimit
                'NumericFocus':self.opt_metrics['solver_option_NumericFocus'],
                'TimeLimit':self.opt_metrics['solver_option_TimeLimit'],
                'Presolve':self.opt_metrics['solver_option_Presolve'],
                'Aggregate':self.opt_metrics['solver_option_Aggregate'],
                # Scaled with the energy values, kept within Gurobi's range [1e-9, 1e-2]
                # (e.g. 1e-6 with scaling 1000 would be 1e-9 minus rounding):
                'FeasibilityTol':min(max(self.opt_metrics['solver_option_FeasibilityTol'] / self.energy_scaling_factor, 1e-9), 1e-2),
                'IntFeasTol':self.__get_int_feas_tol(),
                'MIPGap':mipgap_,
                'Threads':self.opt_metrics.get('solver_option_Threads', 0), # .get(): input files without this key use the solver default (0)
                }
            }
        
        # The options above use Gurobi's names:
        run_dict['solver_options'] = translate_solver_options(
            self.opt_metrics['solver'], run_dict['solver_options']
            )
        
        return run_dict
    
    def __boiler_share_techs(self, tech):
        """
        Return all units of a decentralised boiler (existing, one-to-one
        replacement, new) that exist in the model, for its fixed demand
        share. Calliope groups must not list techs that do not exist.
        """
        units = [
            f"{tech}_old",
            f"{tech}_one_to_one_replacement",
            f"{tech}_new",
            ]
        return [
            unit for unit in units
            if unit in self.tech_list_old or unit in self.tech_list_new
            ]

    # def __create_group_constraints_dict(self, rerun_eps=False, eps_n='inf'):
    def __create_group_constraints_dict(self):
        
        const_techs = [
            'heat_pump_hub',
            'electric_heater_old',
            'oil_boiler_old',
            'oil_boiler_new',
            'oil_boiler_one_to_one_replacement',
            'gas_boiler_old',
            'gas_boiler_new',
            'gas_boiler_one_to_one_replacement',
            'wood_boiler_old',
            'wood_boiler_new',
            'wood_boiler_one_to_one_replacement',
            ] # ensure techs are spelled correctly (no error is thrown if tech doesn't exist)!
        
        # Create district heating labels:
        dhn_list= []
        if self.dhn_qty == 0:
            const_techs.append('district_heating_hub')
            dhn_list.append('district_heating_hub')
        elif self.dhn_qty >= 0:
            for i in range(self.dhn_qty):
                const_techs.append(f"district_heating_hub_{i}")
                dhn_list.append(f"district_heating_hub_{i}")
        
        group_constraints_dict = {
            'constant_heat_sources':{
                'techs': const_techs,
                # 'techs':[
                #     # 'heat_pump_old',
                #     # 'heat_pump_new',
                #     'heat_pump_hub',
                #     'electric_heater_old',
                #     'oil_boiler_old',
                #     'oil_boiler_new',
                #     'gas_boiler_old',
                #     'gas_boiler_new',
                #     'wood_boiler_old',
                #     'wood_boiler_new',
                #     'district_heating_hub',
                #     ], # ensure techs are spelled correctly (no error is thrown if tech doesn't exist)!
                'locs':['New_Techs', 'X1',],
                # 'locs':['X1'],
                # 'locs':[],
                'demand_share_per_timestep_decision':{
                    'heat':None, # if set to 'None', the optimiser chooses a constant value; if a value is given (e.g. 0.2), this value will be used as constant share
                    },
                },
            }
        # self.rerun_eps = True
        # # # self.eps_n = 2091119.65019013
        # self.eps_n = 1707022.26495658
        # 429454470
        # 448447074
        
        if self.rerun_eps: # set epsilon constraint
            group_constraints_dict['systemwide_co2_cap'] = None
            group_constraints_dict['systemwide_co2_cap'] = {
                    'cost_max':{
                        'emissions_co2':float(self.eps_n) - self.fixed_mobility_co2,
                        }
                    }

        # Local wood: annual budget (potential summed over the modelled period):
        group_constraints_dict['local_wood_budget'] = {
            'techs':['wood_supply'],
            'locs':['Limited_Supplies'],
            'carrier_prod_max':{
                'wood':self.supply.get_s_wd_budget() / self.energy_scaling_factor,
                },
            }

        # Max. total wind power capacity (existing and new, all locations):
        if 'wind_power' in self.tech_list:
            wp_cap_max = self.tech_wind_power.get_kWp_max_systemwide()
            if wp_cap_max != 'inf':
                group_constraints_dict['wind_power_cap_max'] = {
                    'techs':['wind_power_old', 'wind_power_new'],
                    'locs':['loc_wp_annual', 'loc_wp_winter'],
                    'energy_cap_max':wp_cap_max / self.energy_scaling_factor,
                    }

        # Constraint in regard to what share of the heat demand shall be supplied by district heating:
        if self.dhn_share_type == 'fixed':
            group_constraints_dict['dhn_demand_share'] = None
            group_constraints_dict['dhn_demand_share'] = {
                # 'techs':['district_heating_hub'],
                'techs':dhn_list,
                'locs':['X1'],
                'demand_share_per_timestep_equals':{
                            'heat':self.dhn_share_val,
                            },
                }
        elif self.dhn_share_type == 'min':
            group_constraints_dict['dhn_demand_share'] = None
            group_constraints_dict['dhn_demand_share'] = {
                # 'techs':['district_heating_hub'],
                'techs':dhn_list,
                'locs':['X1'],
                'demand_share_per_timestep_min':{
                            'heat':self.dhn_share_val,
                            },
                }
            
        elif self.dhn_share_type == 'max':
            group_constraints_dict['dhn_demand_share'] = None
            group_constraints_dict['dhn_demand_share'] = {
                # 'techs':['district_heating_hub'],
                'techs':dhn_list,
                'locs':['X1'],
                'demand_share_per_timestep_max':{
                            'heat':self.dhn_share_val,
                            },
                }

        elif self.dhn_share_type == 'free':
            pass
        
        else:
            raise ValueError("district_heating.demand_share_type invalid!")
            
        # Fixed demand shares of decentralised heating techs:
        if self.hp_fixed_demand_share:
            group_constraints_dict['hp_demand_share'] = None
            group_constraints_dict['hp_demand_share'] = {
                'techs':['heat_pump_hub'],
                'locs':['X1'],
                'demand_share_per_timestep_equals':{
                            'heat':self.hp_fixed_demand_share_val ,
                            },
                }
            
        
        if self.eh_fixed_demand_share:
            group_constraints_dict['eh_demand_share'] = None
            group_constraints_dict['eh_demand_share'] = {
                'techs':['electric_heater_old'],
                'locs':['X1'],
                'demand_share_per_timestep_equals':{
                            'heat':self.eh_fixed_demand_share_val ,
                            },
                }
        
        if self.ob_fixed_demand_share:
            group_constraints_dict['ob_demand_share'] = None
            group_constraints_dict['ob_demand_share'] = {
                'techs':self.__boiler_share_techs('oil_boiler'),
                'locs':['X1', 'New_Techs'],
                'demand_share_per_timestep_equals':{
                            'heat':self.ob_fixed_demand_share_val ,
                            },
                }
        
        if self.gb_fixed_demand_share:
            group_constraints_dict['gb_demand_share'] = None
            group_constraints_dict['gb_demand_share'] = {
                'techs':self.__boiler_share_techs('gas_boiler'),
                'locs':['X1', 'New_Techs'],
                'demand_share_per_timestep_equals':{
                            'heat':self.gb_fixed_demand_share_val ,
                            },
                }
            
        if self.wb_fixed_demand_share:
            group_constraints_dict['wb_demand_share'] = None
            group_constraints_dict['wb_demand_share'] = {
                'techs':self.__boiler_share_techs('wood_boiler'),
                'locs':['X1', 'New_Techs'],
                'demand_share_per_timestep_equals':{
                            'heat':self.wb_fixed_demand_share_val ,
                            },
                }
        
            # 'new_oil_boiler_share':{
            #         'techs':['oil_boiler_new', 'chp_gt_new'], # ensure techs are spelled correctly!
            #         'locs':['New_Techs', 'X1'],
            #         'demand_share_per_timestep_decision':{
            #             'heat':None, # if set to 'None', the optimiser chooses a constant value; if a value is given (e.g. 0.2), this value will be used as constant share
            #             },
            #         },
            #     'old_oil_boiler_share':{
            #         'techs':['oil_boiler_old'],
            #         'locs':['New_Techs', 'X1'],
            #         'demand_share_per_timestep_equals':{
            #             'heat':0.0,
            #             },
            # }
        
        return group_constraints_dict
        
    def __techs_dict_add_power_line(self, techs_dict, colors):
        
        # Virtual power line with infinite capacity and no cost attributed.
        techs_dict['power_line'] = {
            'essentials':{
                'name':'Electrical power transmission',
                'color': colors['power_line'],
                'parent':'transmission',
                'carrier':'electricity'
                },
            'constraints':{
                'energy_eff': 1.0,
                'lifetime': 100
                },
            'costs':{
                'monetary':{
                    'interest_rate': 0.0,
                    'energy_cap_per_distance': 0.0
                    },
                'emissions_co2':{
                    'om_prod': 0.0
                    }
                }
            }
        
        return techs_dict
    
    def __techs_dict_add_gas_line(self, techs_dict, colors):
        
        # Virtual power line with infinite capacity and no cost attributed.
        techs_dict['gas_line'] = {
            'essentials':{
                'name':'gas transmission',
                'color': colors['gas_line'],
                'parent':'transmission',
                'carrier':'gas'
                },
            'constraints':{
                'energy_eff': 1.0,
                'lifetime': 100
                },
            'costs':{
                'monetary':{
                    'interest_rate': 0.0,
                    'energy_cap_per_distance': 0.0
                    },
                'emissions_co2':{
                    'om_prod': 0.0
                    }
                }
            }
        
        return techs_dict
    
    def __techs_dict_add_wood_line(self, techs_dict, colors):
        
        # Virtual power line with infinite capacity and no cost attributed.
        techs_dict['wood_line'] = {
            'essentials':{
                'name':'Wood transmission',
                'color': colors['wood_line'],
                'parent':'transmission',
                'carrier':'wood'
                },
            'constraints':{
                'energy_eff': 1.0,
                'lifetime': 100
                },
            'costs':{
                'monetary':{
                    'interest_rate': 0.0,
                    'energy_cap_per_distance': 0.0
                    },
                'emissions_co2':{
                    'om_prod': 0.0
                    }
                }
            }
        
        return techs_dict
    
    def __techs_dict_add_wet_biomass_line(self, techs_dict, colors):
        
        # Virtual power line with infinite capacity and no cost attributed.
        techs_dict['wet_biomass_line'] = {
            'essentials':{
                'name':'Wet_Biomass transmission',
                'color': colors['wet_biomass_line'],
                'parent':'transmission',
                'carrier':'wet_biomass'
                },
            'constraints':{
                'energy_eff': 1.0,
                'lifetime': 100
                },
            'costs':{
                'monetary':{
                    'interest_rate': 0.0,
                    'energy_cap_per_distance': 0.0
                    },
                'emissions_co2':{
                    'om_prod': 0.0
                    }
                }
            }
        
        return techs_dict
    
    def __techs_dict_add_heat_line(self, techs_dict, colors):
        
        # Virtual power line with infinite capacity and no cost attributed.
        techs_dict['heat_line'] = {
            'essentials':{
                'name':'Heat transmission',
                'color': colors['heat_line'],
                'parent':'transmission',
                'carrier':'heat'
                },
            'constraints':{
                'energy_eff': 1.0,
                'lifetime': 100
                },
            'costs':{
                'monetary':{
                    'interest_rate': 0.0,
                    'energy_cap_per_distance': 0.0
                    },
                'emissions_co2':{
                    'om_prod': 0.0
                    }
                }
            }
        
        return techs_dict

    def __techs_dict_add_heat_biomass_line(self, techs_dict, colors):
        
        # Virtual power line with infinite capacity and no cost attributed.
        techs_dict['heat_biomass_line'] = {
            'essentials':{
                'name':'Heat_biomass transmission',
                'color': colors['heat_line'],
                'parent':'transmission',
                'carrier':'heat_biomass'
                },
            'constraints':{
                'energy_eff': 1.0,
                'lifetime': 100
                },
            'costs':{
                'monetary':{
                    'interest_rate': 0.0,
                    'energy_cap_per_distance': 0.0
                    },
                'emissions_co2':{
                    'om_prod': 0.0
                    }
                }
            }
        
        return techs_dict

    def __techs_dict_add_hp_heat_line(self, techs_dict, colors):
        
        # Virtual heat line with infinite capacity and no cost attributed.
        techs_dict['hp_heat_line'] = {
            'essentials':{
                'name':'Heat transmission for HP heat',
                'color': colors['heat_line'],
                'parent':'transmission',
                'carrier':'heat_hp'
                },
            'constraints':{
                'energy_eff': 1.0,
                'lifetime': 100
                },
            'costs':{
                'monetary':{
                    'interest_rate': 0.0,
                    'energy_cap_per_distance': 0.0
                    },
                'emissions_co2':{
                    'om_prod': 0.0
                    }
                }
            }
        
        return techs_dict
