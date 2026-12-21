# -*- coding: utf-8 -*-
"""
Created on Wed Sep 27 07:19:20 2023

@author: PascalVecsei
"""

"""
Functions to obtain profiles for PV

"""


import pandas as pd
import numpy as np

# Number of roof groups in the roof_data_per_com files:
#   group 0:    existing PV installations
#   groups 1-9: 3 irradiation classes x 3 roof-face sizes,
#               group = 1 + 3*irradiation_class + size_class
#               (irradiation: 1-3 low, 4-6 medium, 7-9 high;
#                size within each class: small, medium, large)
# Not every municipality contains every group; a missing group has no
# columns in the data files and is treated as a group without potential.
NUM_GROUPS = 10

# Roof-face sizes of groups 1-9 (size_class 0, 1, 2 in the numbering above).
# They stand for the plant size classes of the PV feed-in tariff (grid_export
# -> tech_tariffs -> solar_pvrooftop_small / _medium / _large: < 30 kW,
# 30 to < 150 kW, >= 150 kW). Group 0 (existing installations) gets the
# tariff of EXISTING_PV_ROOF_SIZE (most existing rooftop plants are below
# 30 kW). See doc/pv_rooftop_feed_in_tariffs.pdf.
ROOF_SIZES = ('small', 'medium', 'large')
EXISTING_PV_ROOF_SIZE = 'small'

GROUPING_PREFIX = "per_group_combined_grouping" # column prefix in roof_data_per_com files


EXISTING_EPPS_GROUP = 0 #Which of the groups is the group for existing solar installations?

# Roof group that receives the existing rooftop solar thermal installations in
# simulations (group 7 = high irradiation, small roof faces; see group numbering
# above). The roof data contain no information on where existing solar thermal
# collectors are; small, well-irradiated roof faces are the typical location.
# If this group has no potential in a district, SolarThermalType falls back to
# the group with the largest potential (see SolarThermalType).
EXISTING_SOLARTHERMAL_GROUP = 7

#THESE PARAMETERS MUST BE THE SAME AS IN existing_pv_electricity_production_plants.py
EFFICIENCY_TO_USE = 0.18
BASE_IRRADIANCE = 1000.0

def get_roof_group_size(group):
    """
    Roof-face size ('small', 'medium' or 'large', see ROOF_SIZES) of a
    rooftop PV roof group: groups 1-9 by their size class, group 0
    (existing installations) EXISTING_PV_ROOF_SIZE.
    """
    if group == EXISTING_EPPS_GROUP:
        return EXISTING_PV_ROOF_SIZE
    if not 1 <= group < NUM_GROUPS:
        raise ValueError(
            f"Unknown rooftop PV roof group {group} (groups 0 to "
            f"{NUM_GROUPS - 1})."
            )
    return ROOF_SIZES[(group - 1) % 3]

def obtain_com_pvalpine_profile(com_nr, paths):

    path_to_solar_alpine_data = paths.pv_alpine_file

    # pv_alpine_all_data = pd.read_csv(path_to_solar_alpine_data)
    pv_alpine_all_data = pd.read_feather(path_to_solar_alpine_data)

    results = {}

    if str(com_nr) in pv_alpine_all_data.columns:

        profile = pv_alpine_all_data[str(com_nr)] / 1000.0

        capex_opex_increase_factor = 1.0

        results[0] = (profile, capex_opex_increase_factor)

    else:

        k0 = list(pv_alpine_all_data.columns)[1]

        profile = 0.0 * pv_alpine_all_data[k0]
        capex_opex_increase_factor = 1.0
        results[0] = (profile, capex_opex_increase_factor)

    return results


def obtain_com_roof_profile(com_nr, efficiency_overall, paths):

    efficiency = efficiency_overall

    path_roof_dat = paths.pv_roof_dir
    path_epps_unassigned = paths.pv_epps_unassigned_path

    path_pv_profile_file = path_roof_dat + "/" + str(com_nr) + "_pv_profiles_dach.feather"

    path_building_pv_dach = path_roof_dat + "/" + str(com_nr) + "_building_pv_dach.feather"

    epps_unassigned = pd.read_feather(path_epps_unassigned)

    pv_profiles = pd.read_feather(path_pv_profile_file)

    pv_building_data = pd.read_feather(path_building_pv_dach)



    epp_power_unassigned = 0.0
    epp_power_assigned_only_to_egid = 0.0
    if com_nr in epps_unassigned.index:
        com_line = epps_unassigned[epps_unassigned.index == com_nr].iloc[0]
        epp_power_unassigned = com_line["non_assigned_power"]
        epp_power_assigned_only_to_egid = com_line["only_assigned_to_egid_power"]

    results = {}

    for group_number in range(NUM_GROUPS):

        # print("GROUP = ", group_number)

        # Existing installations use a fixed efficiency, all other groups
        # the configured one (must not carry over to the following groups):
        efficiency = EFFICIENCY_TO_USE if group_number == EXISTING_EPPS_GROUP else efficiency_overall

        if GROUPING_PREFIX+'_group_'+str(group_number)+'_sumprofile' in pv_profiles.columns:

            sumprofile = pv_profiles[GROUPING_PREFIX+'_group_'+str(group_number)+'_sumprofile']

            energysum = pv_building_data[GROUPING_PREFIX+'_group_'+str(group_number)+'_energysum'].sum()
            areasum = pv_building_data[GROUPING_PREFIX+'_group_'+str(group_number)+'_areasum'].sum()

        else:
            sumprofile = np.zeros(8760)
            energysum = 0
            areasum = 0

        peakpower = areasum * BASE_IRRADIANCE * efficiency / 1000.0

        peakpower_profile = efficiency * np.max(sumprofile)

        capex_opex_increase_factor = peakpower / peakpower_profile if peakpower_profile > 0 else 100.0 # roof group without potential (as for custom districts)

        pv_profile = sumprofile * efficiency

        if group_number == EXISTING_EPPS_GROUP and energysum > 0:
            pv_profile = ((peakpower + epp_power_assigned_only_to_egid + epp_power_unassigned)/peakpower) * pv_profile
        elif energysum == 0:
            pv_profile = 0* pv_profile
        results[group_number] = (pv_profile, capex_opex_increase_factor)

    return results

def obtain_custom_district_roof_profile(com_nrs, 
                                        egid_list, 
                                        efficiency_overall, 
                                        paths, 
                                        manual_district_df_solar_rooftop_profiles_path = None,
                                        manual_district_df_solar_rooftop_building_data_path = None
                                        ):
    #calculate the roof profile for a 
    # custom district based on custom district 
    # (which can contain parts of different municipalities)
    # This also includes the functionality for manual districts, which are read as a separate municiaplity.

    group_profiles = [[] for _ in range(NUM_GROUPS)]
    area_sums = [[] for _ in range(NUM_GROUPS)]
    energy_sums = [[] for _ in range(NUM_GROUPS)]

    for com_nr in com_nrs:
        efficiency = efficiency_overall

        path_roof_dat = paths.pv_roof_dir

        path_epps_unassigned = paths.pv_epps_unassigned_path

        if com_nr == "MANUAL":

            path_pv_profile_file = manual_district_df_solar_rooftop_profiles_path

            path_building_pv_dach = manual_district_df_solar_rooftop_building_data_path

        else:

            path_pv_profile_file = path_roof_dat + "/" + str(com_nr) + "_pv_profiles_dach.feather"

            path_building_pv_dach = path_roof_dat + "/" + str(com_nr) + "_building_pv_dach.feather"

        epps_unassigned = pd.read_feather(path_epps_unassigned)

        pv_profiles = pd.read_feather(path_pv_profile_file)

        pv_building_data = pd.read_feather(path_building_pv_dach)

        pv_building_data_loc = pv_building_data[pv_building_data.index.isin(egid_list)]


        # Number of PCA components per group (= highest prefactor index + 1).
        # Groups without any prefactor columns (e.g. group not present in this
        # municipality) get 0 components.
        number_of_pcas_per_cat = [0 for i in range(NUM_GROUPS)]
        for s in pv_building_data_loc.columns:
            # print(s)
            if s.startswith(GROUPING_PREFIX+"_group_") and 'pca_prefactor' in s:
                group = int(s.split("group_")[-1].split("_")[0])
                prefn = int(s.split("prefactor_")[1])

                if group < NUM_GROUPS and number_of_pcas_per_cat[group] < prefn + 1:
                    number_of_pcas_per_cat[group] = prefn + 1

        for group_number in range(NUM_GROUPS):
            areasum = 0
            energysum = 0

            if GROUPING_PREFIX+'_group_'+str(group_number)+'_sumprofile' not in pv_profiles.columns:
                # Roof group not present in this municipality (no columns at
                # all): no potential, as in obtain_com_roof_profile.
                sumprofile = np.zeros(len(pv_profiles))
                area_sums[group_number].append(areasum)
                energy_sums[group_number].append(energysum)
                group_profiles[group_number].append(sumprofile)
                continue

            sumprofile = pv_profiles[GROUPING_PREFIX+'_group_'+str(group_number)+'_sumprofile'] * 0.0

            profiles = np.array([pv_profiles[GROUPING_PREFIX+"_group_"+str(group_number)+"_pca_meanprofile"]]+
                      [pv_profiles[GROUPING_PREFIX+"_group_"+str(group_number)+"_pca_componentprofile_"+str(_)]
                      for _ in range(number_of_pcas_per_cat[group_number])])

            for i in range(len(pv_building_data_loc)):
                line = pv_building_data_loc.iloc[i]

                if line[GROUPING_PREFIX+"_group_"+str(group_number)+"_energysum"] > 0:

                    prefs = np.array([1.0] 
                                     + [line[GROUPING_PREFIX+"_group_"
                                             +str(group_number)
                                             +"_pca_prefactor_"+str(_)] 
                                             for _ in range(number_of_pcas_per_cat[group_number])])

                    profile_loc = np.abs(np.sum(prefs[:, np.newaxis] * profiles, axis = 0))
                    profile_loc = profile_loc/np.sum(profile_loc)
                    
                    sumprofile += profile_loc * line[GROUPING_PREFIX+"_group_"+str(group_number)+"_energysum"]
                    areasum += line[GROUPING_PREFIX+"_group_"+str(group_number)+"_areasum"]
                    energysum += line[GROUPING_PREFIX+"_group_"+str(group_number)+"_energysum"]


            area_sums[group_number].append(areasum)
            energy_sums[group_number].append(energysum)
            group_profiles[group_number].append(sumprofile)

    tot_area_sums = np.sum(area_sums, axis = 1)
    tot_energy_sums = np.sum(energy_sums, axis = 1)

    tot_group_profiles = np.sum(group_profiles, axis = 1)



    results = {}

    for group_number in range(NUM_GROUPS):

        # print("GROUP = ", group_number)

        # Existing installations use a fixed efficiency, all other groups
        # the configured one (must not carry over to the following groups):
        efficiency = EFFICIENCY_TO_USE if group_number == EXISTING_EPPS_GROUP else efficiency_overall

        sumprofile = tot_group_profiles[group_number]

        energysum = tot_energy_sums[group_number]
        areasum = tot_area_sums[group_number]

        peakpower = areasum * BASE_IRRADIANCE * efficiency / 1000.0

        peakpower_profile = efficiency * np.max(sumprofile)

        capex_opex_increase_factor = peakpower / peakpower_profile if peakpower_profile > 0 else 100.0

        pv_profile = sumprofile * efficiency

        results[group_number] = (pv_profile, capex_opex_increase_factor)

    return results






