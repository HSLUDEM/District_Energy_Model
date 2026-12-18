# -*- coding: utf-8 -*-
"""
Created on Wed Apr 10 16:27:46 2024

@author: UeliSchilt
"""
import numpy as np
import pandas as pd

from input_files import inputs as inp
from district_energy_model.techs.dem_tech_core import TechCore
from district_energy_model.dem_costs import annuity_factor

NUM_DH_CATEGORIES = 3 # includes category "already built", does not include category "too expensive to build"

# Options for tech_dict['simulation_grid_category_fill'] (see inputs.py):
GRID_CATEGORY_FILL_OPTIONS = ('category_order', 'cheapest_first')
DEFAULT_GRID_CATEGORY_FILL = 'category_order'

# Options for tech_dict['demand_share_type'] that use the current district
# heating share (computed in update_district_heating_categories) instead of
# tech_dict['demand_share_val'], and the constraint type they map to:
CURRENT_DEMAND_SHARE_TYPES = {
    'fixed_current': 'fixed',
    'min_current': 'min',
    }

class DistrictHeating(TechCore):
    
    def __init__(self, tech_dict, com_nr, df_com_yr, df_meta, energy_demand):
    
        """
        Initialise technology parameters.
        
        Parameters
        ----------
        
        tech_dict : dict
            Dictionary with technology parameters (subset of scen_techs).
    
        Returns
        -------
        n/a
        """
        super().__init__(tech_dict)
        
        # Initialize properties:
        self.update_tech_properties(tech_dict)
        self.num_dh_categories = NUM_DH_CATEGORIES
        # Carrier types:
        self.output_carrier = 'heat'
        
        # Accounting:
        self._m_h = [] # heat import [kWh]
        self._v_h = [] # heat output [kWh]
        self._v_co2 = []
        self._v_h_by_categories = []

        self.update_district_heating_categories(df_com_yr, energy_demand, 'space_heating_demand_estimation_kWh')
        
    def update_district_heating_categories(
            self,
            df_com_yr,
            energy_demand,
            column_name_for_heat_demand_space_heating
            ): #Update the district heating categories based on closeness data
        
        energy_to_power_conversion_factor = energy_demand.get_d_h().max() / energy_demand.get_d_h_yr() # [kWh_max/kWh_tot] = [-]
        

        
        # Heat demand of buildings already connected to DH:
        mask_dh = (df_com_yr['Heating_System'] == 'v_h_dh')
        dh_already_existing_share_energy = (
            df_com_yr.loc[
                mask_dh, 
                column_name_for_heat_demand_space_heating
                ].sum()
            +df_com_yr.loc[
                mask_dh, 
                'DHW_demand_estimation_kWh'
                ].sum())
        
        
        # Heat demand of buildings not yet connected to DH, divided into DH-categories:
        dh_new_categories_energy = []
        dh_new_categories_energy_sum = 0.0
        for i in range(self.num_dh_categories + 1):
        
            # Filter rows:
            # - not already using district heating
            # - belonging to the current distance category
            mask = (
                (df_com_yr['Heating_System'] != 'v_h_dh') &
                (df_com_yr['dh_distance_cat'] == i)
            )
        
            # Sum space heating demand
            space_heating_sum = df_com_yr.loc[
                mask,
                column_name_for_heat_demand_space_heating
            ].sum()
        
            # Sum domestic hot water demand
            dhw_sum = df_com_yr.loc[
                mask,
                'DHW_demand_estimation_kWh'
            ].sum()
        
            # Store combined energy demand
            total_energy = space_heating_sum + dhw_sum
        
            dh_new_categories_energy.append(total_energy)
            dh_new_categories_energy_sum += total_energy
            

        # # FOR TROUBLESHOOTING:         
        # print("\n ============================================================")

            
        # # Heat demand of all buildings:
        # total_share_energy = ( # For testing
        #     df_com_yr[column_name_for_heat_demand_space_heating].sum()
        #     + df_com_yr['DHW_demand_estimation_kWh'].sum()
        #     )
        
        # existing_and_new_sum = (
        #     dh_already_existing_share_energy
        #     + dh_new_categories_energy_sum
        #     )
        
        # print("dem_tech_district_heating.py")
        # print("-------------------------------\n")
        # print(f"d_h_yr: {energy_demand.get_d_h_yr()}")
        # print(f"total_share_energy: {total_share_energy} (should be same as d_h_yr)")
        # print(f"dh_already_existing_share_energy: {dh_already_existing_share_energy}")
        # for i in range(self.num_dh_categories + 1):
        #     print(f"dh_new_categories_energy_{i}: {dh_new_categories_energy[i]}")
        # print(f"dh_new_categories_energy_sum: {dh_new_categories_energy_sum}")
        # print("\n")
        # print(f"existing_and_new_sum: {existing_and_new_sum}")
        # print("\n ============================================================")
        # print("\n ============================================================")

        
        # dh_new_categories_energy = [
        #     (
        #         df_com_yr.loc[
        #             (df_com_yr['Heating_System'] != 'v_h_dh') & (df_com_yr['dh_distance_cat'] == i),
        #             column_name_for_heat_demand_space_heating].sum() + df_com_yr.loc[
        #                 (df_com_yr['Heating_System'] != 'v_h_dh') & (df_com_yr['dh_distance_cat'] == i), 
        #                 'DHW_demand_estimation_kWh'
        #                 ].sum()
        #     )
        #                                 for i in range(self.num_dh_categories+1)
        #                                 ]
        
        dh_already_existing_share_length = df_com_yr.loc[
            df_com_yr['Heating_System'] == 'v_h_dh', 
            'avg_dh_connection_distance'
            ].sum()
        dh_new_categories_length = [
            df_com_yr.loc[
                (df_com_yr['Heating_System'] != 'v_h_dh') 
                & (df_com_yr['dh_distance_cat'] == i), 
                'avg_dh_connection_distance'
                        ].sum()
                        for i in range(self.num_dh_categories+1)]
        
        # Share (as kW of max demand) per DH category:
        kW_per_category = ([dh_already_existing_share_energy*energy_to_power_conversion_factor]
                           # +[dh_new_categories_energy[i+1]*energy_to_power_conversion_factor 
                           #   for i in range(self.num_dh_categories)]) # Add here + 1?
                           +[dh_new_categories_energy[i+1]*energy_to_power_conversion_factor 
                             for i in range(self.num_dh_categories)]) 
        
        if dh_already_existing_share_length > 0:
            length_per_kW_existing = [
                dh_already_existing_share_length/(dh_already_existing_share_energy*energy_to_power_conversion_factor)
                ]
        else:
            length_per_kW_existing = [0.0]
        
        # length_per_kW_new = [
        #     # dh_new_categories_length[i+1]/(dh_new_categories_energy[i+1]*energy_to_power_conversion_factor)
        #     # for i in range(self.num_dh_categories)
        #     dh_new_categories_length[i]/(dh_new_categories_energy[i]*energy_to_power_conversion_factor)
        #     for i in range(self.num_dh_categories+1)
        #     ]
        
        length_per_kW_new = []
        for i in range(self.num_dh_categories):
        
            denominator = (
                dh_new_categories_energy[i+1]
                * energy_to_power_conversion_factor
            )
        
            if denominator > 0:
                value = dh_new_categories_length[i+1] / denominator
            else:
                value = 0.0
        
            length_per_kW_new.append(value)
        
        length_per_kW = length_per_kW_existing + length_per_kW_new
        
        # length_per_kW = ([dh_already_existing_share_length/(dh_already_existing_share_energy*energy_to_power_conversion_factor)]
        #                  +[dh_new_categories_length[i+1]/(dh_new_categories_energy[i+1]*energy_to_power_conversion_factor) 
        #                      for i in range(self.num_dh_categories)])

        # Capacity of the existing network (category 0) before the cap by
        # grid_kW_th_max below (used by check_current_demand_share_feasibility):
        self._kW_th_existing_network = kW_per_category[0]

        if self._grid_kW_th_max != 'inf':
            dists_kw_per_category = np.array([0]+[sum(kW_per_category[:i+1]) for i in range(len(kW_per_category))])
            dists_kw_per_category[dists_kw_per_category > self._grid_kW_th_max] = self._grid_kW_th_max
            kW_per_category = dists_kw_per_category[1:]-dists_kw_per_category[:-1]

        self._investment_cost_grid_categories = []
        self._maintenance_cost_grid_categories = []
        self._kW_th_max_grid_categories = []
        self._v_h_by_categories = [] # split refers to the old categories
        
        if self._closeness_based_dh_expansion_cost:
            self.dhn_qty = len(kW_per_category)
            for i in range(self.dhn_qty):
                self._kW_th_max_grid_categories.append(kW_per_category[i])
                self._investment_cost_grid_categories.append(length_per_kW[i]*self._investment_dh_grid_per_m if i>0 else 0)
                self._maintenance_cost_grid_categories.append(length_per_kW[i]*self._maintenance_cost_dh_grid_per_m)
        else:
            self.dhn_qty = 2
            self._investment_cost_grid_categories = [0, self._capex]
            self._maintenance_cost_grid_categories = [self._maintenance_cost, self._maintenance_cost]
            self._kW_th_max_grid_categories = [kW_per_category[0], 
                                               self._grid_kW_th_max-kW_per_category[0] 
                                                    if self._grid_kW_th_max != 'inf' 
                                                    else self._grid_kW_th_max]

        # Current district heating share (used by demand_share_type
        # 'fixed_current' and 'min_current'): heat demand of the buildings
        # connected to DH today (the same quantity that sizes category 0, i.e.
        # their renovated demand after the total renovation) divided by the
        # annual heat demand used by the optimisation. The last call of this
        # method sees the final heat demand (see dem.py), so the share is
        # consistent with it. With a constant share in every hour, the DH peak
        # is share * peak demand = capacity of category 0, i.e. today's network
        # is filled exactly and needs no expansion (except with building
        # inertia flexibility, whose demand peak can be higher).
        d_h_yr = energy_demand.get_d_h_yr()
        if d_h_yr > 0:
            self._current_demand_share_val = (
                dh_already_existing_share_energy / d_h_yr
                )
        else:
            self._current_demand_share_val = 0.0

        if self._demand_share_type in CURRENT_DEMAND_SHARE_TYPES:
            print(
                f"District heating share ({self._demand_share_type}): "
                f"{self._current_demand_share_val:.6f} "
                f"(heat demand of buildings connected to DH today "
                f"{dh_already_existing_share_energy:.1f} kWh / "
                f"d_h_yr {d_h_yr:.1f} kWh; space heating column "
                f"'{column_name_for_heat_demand_space_heating}')"
                )
            # Sanity check: the column sums should equal d_h_yr:
            column_sum = (
                df_com_yr[column_name_for_heat_demand_space_heating].sum()
                + df_com_yr['DHW_demand_estimation_kWh'].sum()
                )
            if abs(column_sum - d_h_yr) > 1e-6*max(abs(d_h_yr), 1.0):
                print(
                    "Warning: district heating share: heat demand from "
                    f"column '{column_name_for_heat_demand_space_heating}' "
                    f"plus hot water ({column_sum:.1f} kWh) differs from "
                    f"d_h_yr ({d_h_yr:.1f} kWh)."
                    )

        
    def update_tech_properties(self, tech_dict):
        
        """
        Updates the district heating technology properties based on a new tech_dict.
        
        Parameters
        ----------
        tech_dict : dict
            Dictionary with updated technology parameters.

        Returns
        -------
        None
        """
        # Properties:
        self._demand_share_type = tech_dict['demand_share_type']
        self._demand_share_val = tech_dict['demand_share_val']
        self._import_kW_th_max = tech_dict['import_kW_th_max']
        self._grid_kW_th_max = tech_dict['grid_kW_th_max']
        self._lifetime = tech_dict['lifetime']
        self._tariff_CHFpkWh = tech_dict['tariff_CHFpkWh']
        self._interest_rate = tech_dict['interest_rate']
        self._co2_intensity = tech_dict['co2_intensity']

        self._investment_dh_grid_per_m = tech_dict['investment_dh_grid_per_m']
        self._maintenance_cost_dh_grid_per_m = tech_dict['maintenance_cost_dh_grid_per_m']
        self._closeness_based_dh_expansion_cost = tech_dict['closeness_based_dh_expansio_cost']
        self._capex = tech_dict['capex']
        self._maintenance_cost = tech_dict['maintenance_cost']
        self._simulation_grid_category_fill = tech_dict.get(
            'simulation_grid_category_fill', DEFAULT_GRID_CATEGORY_FILL
            )
        if self._simulation_grid_category_fill not in GRID_CATEGORY_FILL_OPTIONS:
            raise ValueError(
                "district_heating: invalid value for 'simulation_grid_category_fill': "
                f"{self._simulation_grid_category_fill!r}. "
                f"Options: {', '.join(repr(o) for o in GRID_CATEGORY_FILL_OPTIONS)}."
                )

        self._source_import = tech_dict['heat_sources']['import']
        self._source_chp_gt = tech_dict['heat_sources']['chp_gt']
        self._source_steam_turbine = tech_dict['heat_sources']['steam_turbine']
        self._source_waste_to_energy =\
            tech_dict['heat_sources']['waste_to_energy']
        self._source_heat_pump_cp = tech_dict['heat_sources']['heat_pump_cp']
        self._source_heat_pump_cp_lt = tech_dict['heat_sources']['heat_pump_cp_lt']
        self._source_oil_boiler_cp = tech_dict['heat_sources']['oil_boiler_cp']
        self._source_electric_heater_cp = tech_dict['heat_sources']['electric_heater_cp']

        self._source_wood_boiler_cp = tech_dict['heat_sources']['wood_boiler_cp']
        self._source_gas_boiler_cp = tech_dict['heat_sources']['gas_boiler_cp']
        self._source_waste_heat = tech_dict['heat_sources']['waste_heat']
        self._source_deep_geothermal = tech_dict['heat_sources']['deep_geothermal']

        self._source_biomass = tech_dict['heat_sources']['biomass']

        self._power_up_for_replacement = 0.0

        # Update input dict:
        self.__tech_dict = tech_dict
        
    def update_df_results(self, df):
        
        df['m_h_dh'] = self.get_m_h()
        df['v_h_dh'] = self.get_v_h()
        df['v_co2_dh'] = self.get_v_co2()
        
        return df
    
    def reduce_timeframe(self, n_days):
        """
        Reduce the hourly timeseries to the first n days.

        Parameters
        ----------
        n_days : int
            Number of days (starting at the first day of the year).

        Returns
        -------
        None.

        """        
        n_hours = n_days*24
        
        self._m_h = self._m_h[:n_hours]
        self._v_h = self._v_h[:n_hours]
        self._v_co2 = self._v_co2[:n_hours]
    
    def compute_v_h(self, src_h_yr, d_h_profile):

        tmp_df = pd.DataFrame({'d_h_profile':d_h_profile})        
    
        tmp_df['v_h'] = tmp_df['d_h_profile']*src_h_yr
    
        self._v_h = np.array(tmp_df['v_h'])
        self._m_h = self._v_h.copy()
        
        self.__compute_v_co2()
        
    def update_m_h(self, m_h_updated):
        
        if len(m_h_updated) != len(self._m_h):
            raise ValueError("m_h_updated must have the same length as m_h!")
            
        self._m_h = np.array(m_h_updated)
        
        self.__compute_v_co2()
        
    def update_v_h(self, v_h_updated):
        
        if len(v_h_updated) != len(self._v_h):
            raise ValueError("v_h_updated must have the same length as v_h!")
            
        self._v_h = np.array(v_h_updated)
        
        self.__compute_v_co2()
        
    # def __compute_v_co2_init(self): # base scenario calculation
    #     self.len_test(self._v_h)        
    #     self._v_co2 = self._v_h*self.__tech_dict['co2_intensity']
        
    def __compute_v_co2(self):
        self.len_test(self._m_h)        
        self._v_co2 = self._m_h*self.__tech_dict['co2_intensity']
        
    def create_techs_dict(self, techs_dict, color, energy_scaling_factor):

        # techs_dict['district_heating'] = {
        #     'essentials':{
        #         'name':'District Heating',
        #         'color':color,
        #         'parent':'supply',
        #         'carrier':'heat',
        #         },
        #     'constraints':{
        #         'resource':'inf',
        #         'energy_cap_max':self._kW_th_max,
        #         'lifetime':self._lifetime
        #         },
        #     'costs':{
        #         'monetary':{
        #             'om_con':self._tariff_CHFpkWh,
        #             'interest_rate':self._interest_rate,
        #             },
        #         'emissions_co2':{
        #             'om_prod':self._co2_intensity,
        #             }
        #         }
        #     }
        
        # Hub, where all heat sources are fed into the grid:


        # self._investment_cost_grid_categories = [self._capex]
        # self._maintenance_cost_grid_categories = [self._maintenance_cost]
        # self._kW_th_max_grid_categories = [self._grid_kW_th_max]

        for i in range(len(self._investment_cost_grid_categories)):
            techs_dict['district_heating_hub_'+str(i)] = {
                'essentials':{
                    'name': 'District Heating Hub',
                    'parent':'conversion',
                    'carrier_in':'heat_dh',
                    'carrier_out':'heat',
                    },
                'constraints':{
                    'energy_cap_max':self._kW_th_max_grid_categories[i] / energy_scaling_factor if self._kW_th_max_grid_categories[i] != 'inf' else 'inf',
                    'energy_eff':1.0, # Here we could account for grid losses
                    'lifetime':self._lifetime,
                    # 'export_carrier': 'heat',
                    },
                'costs':{
                    'monetary':{
                        'om_con':0.0, # costs are reflected in supply techs
                        'interest_rate':self._interest_rate if (self._kW_th_max_grid_categories[i] == 'inf' or self._kW_th_max_grid_categories[i]>0) else 0,
                        'energy_cap': self._investment_cost_grid_categories[i]*energy_scaling_factor if (self._kW_th_max_grid_categories[i] == 'inf' or self._kW_th_max_grid_categories[i]>0) else 0,
                        'om_annual': self._maintenance_cost_grid_categories[i]*energy_scaling_factor if (self._kW_th_max_grid_categories[i] == 'inf' or self._kW_th_max_grid_categories[i]>0) else 0,
                        # 'export': -1e-5,
                        },
                    } 
                }
        
        dh_techs_label_list = ['district_heating_hub_'+str(i) for i in range(len(self._investment_cost_grid_categories))]
        
        # Heat import from outside the district:
        if self._source_import == False:
            self._import_kW_th_max = 0.0
            
        techs_dict['district_heating_import'] = {
            'essentials':{
                'name':'District Heating Import',
                'color':color,
                'parent':'supply',
                'carrier':'heat_dhimp',
                },
            'constraints':{
                'resource':'inf',
                'energy_cap_max':self._import_kW_th_max / energy_scaling_factor if self._import_kW_th_max != 'inf' else 'inf',
                'lifetime':self._lifetime
                },
            'costs':{
                'monetary':{
                    'om_con':self._tariff_CHFpkWh * energy_scaling_factor,
                    'interest_rate':self._interest_rate,
                    },
                'emissions_co2':{
                    'om_prod':self._co2_intensity * energy_scaling_factor,
                    }
                }
            }
        dh_techs_label_list.append('district_heating_import')
            
        
        # ----------------------------------------
        # Conversion technologies for connected technologies:
            
        # District heat import (dhimp):
        # if self._source_import:
        techs_dict['conv_dhimp_dh'] = {
            'essentials':{
                'name':'Conversion: DHImp to DH',
                'parent':'conversion',
                'carrier_in':'heat_dhimp',
                'carrier_out':'heat_dh',
                },
            'constraints':{
                'energy_cap_max':'inf',
                'energy_eff':1.0, # Here we could account for transmission losses
                'lifetime':self._lifetime,
                },
            'costs':{
                'monetary':{
                    'om_con': 0.0, # costs are reflected in supply techs
                    'interest_rate':0.0,
                    },
                } 
            }
        dh_techs_label_list.append('conv_dhimp_dh')
        
        # Combined heat and power gas turbine (chpgt):
        if self._source_chp_gt:
            techs_dict['conv_chpgt_dh'] = {
                'essentials':{
                    'name':'Conversion: CHPGT to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_chpgt',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_chpgt_dh')
        
        # Steam turbine (st):
        if self._source_steam_turbine:
            techs_dict['conv_st_dh'] = {
                'essentials':{
                    'name':'Conversion: ST to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_st',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_st_dh')

        # Waste-to-energy (wte):
        if self._source_waste_to_energy:
            techs_dict['conv_wte_dh'] = {
                'essentials':{
                    'name':'Conversion: WtE to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_wte',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_wte_dh')
        
        # Heat pump central plant (hpcp):
        if self._source_heat_pump_cp:
            techs_dict['conv_hpcp_dh'] = {
                'essentials':{
                    'name':'Conversion: HPCP to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_hpcp',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_hpcp_dh')

        # Heat pump central plant (from low T heat) (hpcplt):
        if self._source_heat_pump_cp_lt:
            techs_dict['conv_hpcplt_dh'] = {
                'essentials':{
                    'name':'Conversion: HPCPLT to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_hpcplt',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_hpcplt_dh')

        # Oil boiler central plant (obcp):
        if self._source_oil_boiler_cp:
            techs_dict['conv_obcp_dh'] = {
                'essentials':{
                    'name':'Conversion: OBCP to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_obcp',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_obcp_dh')

        # Electric heater central plant (ehcp):
        if self._source_electric_heater_cp:
            techs_dict['conv_ehcp_dh'] = {
                'essentials':{
                    'name':'Conversion: EHCP to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_ehcp',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_ehcp_dh')

        # Wood boiler central plant (wbcp):
        if self._source_wood_boiler_cp:
            techs_dict['conv_wbcp_dh'] = {
                'essentials':{
                    'name':'Conversion: WBCP to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_wbcp',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_wbcp_dh')

        # Waste heat (wh)
        if self._source_waste_heat:
            techs_dict['conv_wh_dh'] = {
                'essentials':{
                    'name':'Conversion: WH to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_wh',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_wh_dh')


        # Deep geothermal (dgt)
        if self._source_deep_geothermal:
            techs_dict['conv_dgt_dh'] = {
                'essentials':{
                    'name':'Conversion: DGT to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_dgt',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_dgt_dh')

        # Gas boiler central plant (gbcp):
        if self._source_gas_boiler_cp:
            techs_dict['conv_gbcp_dh'] = {
                'essentials':{
                    'name':'Conversion: GBCP to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_gbcp',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_gbcp_dh')

        # Biomass technologies (biomass : aguh, ...):
        if self._source_biomass:
            techs_dict['conv_biomass_dh'] = {
                'essentials':{
                    'name':'Conversion: Heat_biomass to DH',
                    'parent':'conversion',
                    'carrier_in':'heat_biomass',
                    'carrier_out':'heat_dh',
                    },
                'constraints':{
                    'energy_cap_max':'inf',
                    'energy_eff':1.0, # Here we could account for transmission losses
                    'lifetime':self._lifetime,
                    },
                'costs':{
                    'monetary':{
                        'om_con': 0.0, # costs are reflected in supply techs
                        'interest_rate':0.0,
                        },
                    } 
                }
            dh_techs_label_list.append('conv_biomass_dh')


        return techs_dict, dh_techs_label_list
    
    def get_dhn_qty(self):
        return self.dhn_qty
    
    def get_m_h(self):
        self.len_test(self._m_h)
        return self._m_h
        
    def get_v_h(self):
        self.len_test(self._v_h)
        return self._v_h
    
    def get_v_co2(self):
        self.len_test(self._v_co2)
        return self._v_co2
    
    def get_demand_share_type(self):
        # 'fixed_current'/'min_current' are 'fixed'/'min' constraints with the
        # current share (see update_district_heating_categories):
        return CURRENT_DEMAND_SHARE_TYPES.get(
            self._demand_share_type, self._demand_share_type
            )
    
    def get_demand_share_val(self):
        if self._demand_share_type in CURRENT_DEMAND_SHARE_TYPES:
            return self._current_demand_share_val
        return self._demand_share_val

    def check_current_demand_share_feasibility(self):
        """
        Raise an error if the current district heating share can't be
        delivered because grid_kW_th_max is below the capacity of the existing
        network (category 0, which grid_kW_th_max caps in
        update_district_heating_categories). Only relevant for the
        demand_share_type options 'fixed_current' and 'min_current'.
        """
        if (
                self._demand_share_type in CURRENT_DEMAND_SHARE_TYPES
                and self._grid_kW_th_max != 'inf'
                and self._kW_th_existing_network
                    > self._grid_kW_th_max*(1.0 + 1e-9)
                ):
            raise ValueError(
                "district_heating: demand_share_type "
                f"'{self._demand_share_type}' requires a district heating "
                f"capacity of {self._kW_th_existing_network:.1f} kW (existing "
                "network, i.e. current share times peak heat demand), but "
                f"grid_kW_th_max is {self._grid_kW_th_max} kW. The share "
                f"{self._current_demand_share_val:.6f} can't be delivered "
                "(infeasible model). Increase grid_kW_th_max or use another "
                "demand_share_type."
                )
    
    def get_power_up_for_replacement(self):
        return self._power_up_for_replacement
    
    def set_power_up_for_replacement(self, value):
        self._power_up_for_replacement = value

    def get_energy_costs(self):
        return sum(self._m_h*self._tariff_CHFpkWh)
    
    def get_total_capex(self):
        capex = 0
        for i, v_h in enumerate(self._v_h_by_categories):
            capex += self._investment_cost_grid_categories[i]*np.max(v_h)
            #print(f"Category {i} capex: {self._investment_cost_grid_categories[i]*np.max(v_h)}", f"Category {i}: maintencance: {self._maintenance_cost_grid_categories[i]*np.max(v_h)}")
        return capex
    
    def get_total_maintenance(self):
        maintenance_cost = 0
        for i, v_h in enumerate(self._v_h_by_categories):
            maintenance_cost += self._maintenance_cost_grid_categories[i]*np.max(v_h)
        return maintenance_cost
    
    def update_v_h_by_categories(self, new_v_h_of_category):
        """
        Append the hourly heat output of the next grid category (used by the
        optimisation, which adds the hub flows category by category). A
        complete set from an earlier run is discarded first, so that repeated
        runs (e.g. pareto front) do not accumulate categories.
        """
        if len(self._v_h_by_categories) >= len(self._kW_th_max_grid_categories):
            self._v_h_by_categories = []
        self._v_h_by_categories.append(new_v_h_of_category)

    def compute_v_h_by_categories(self):
        """
        Split the hourly district heating output (v_h) into the grid
        categories (simulation; the optimisation takes the hub flows instead).

        The split is done on the peak output: category 0 (existing grid, no
        investment cost) is filled first, then the expansion categories, each
        up to its capacity (_kW_th_max_grid_categories), in the order given by
        the setting 'simulation_grid_category_fill':
        - 'category_order' (default): categories 1, 2, 3 (nearest buildings,
          by mean connection distance, connect first);
        - 'cheapest_first': from the lowest to the highest annual cost per kW
          (annualised investment cost plus maintenance cost), as the
          optimiser fills the hubs (district_heating_hub_<i>).
        Peak output beyond the total capacity is assigned to the last filled
        category with a capacity > 0 (no check, the user is responsible for a
        feasible scenario).
        Every hour is then split with the category shares at the peak
        (v_h_cat_i(t) = v_h(t) * peak_i / peak), so the peak of each category
        is its share of the peak. If the peak is 0, all categories are 0.

        The result replaces any previous split and is used by
        get_total_capex() and get_total_maintenance().
        """
        caps = self._kW_th_max_grid_categories
        n_cat = len(caps)
        if self._simulation_grid_category_fill == 'cheapest_first':
            af = annuity_factor(self._lifetime, self._interest_rate)
            order = [0] + sorted(
                range(1, n_cat),
                key=lambda i: (
                    self._investment_cost_grid_categories[i]*af
                    + self._maintenance_cost_grid_categories[i]
                    )
                )
        else: # 'category_order'
            order = list(range(n_cat))

        v_h = np.asarray(self._v_h, dtype=float)
        peak = float(np.max(v_h)) if v_h.size > 0 else 0.0

        # Split the peak into the categories:
        rest = max(peak, 0.0)
        peak_by_categories = [0.0]*n_cat
        for i in order:
            if caps[i] == 'inf':
                p_cat = rest
            else:
                p_cat = min(rest, max(float(caps[i]), 0.0))
            rest -= p_cat
            peak_by_categories[i] = p_cat

        if n_cat > 0 and rest > 0:
            overflow_cat = order[-1]
            for i in reversed(order):
                if caps[i] == 'inf' or caps[i] > 0:
                    overflow_cat = i
                    break
            peak_by_categories[overflow_cat] += rest

        # Every hour is split with the shares at the peak:
        if peak > 0:
            self._v_h_by_categories = [
                v_h*(p_cat/peak) for p_cat in peak_by_categories
                ]
        else:
            self._v_h_by_categories = [np.zeros_like(v_h) for _ in range(n_cat)]

    def get_v_h_by_categories(self):
        return self._v_h_by_categories
    