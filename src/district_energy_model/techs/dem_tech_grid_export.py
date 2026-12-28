# -*- coding: utf-8 -*-
"""
Created on Wed Apr 10 16:00:15 2024

@author: PascalVecsei
"""

import os

import numpy as np
import pandas as pd

from district_energy_model.techs.dem_tech_core import TechCore

# Technologies that can have their own feed-in tariff (grid_export ->
# tech_tariffs), by DEM technology name. Storages (e.g. bes) are not included:
# they export at the default tariff. National generation cannot be exported.
# The Calliope techs of each technology are listed in
# dem_calliope.GRID_EXPORT_TECH_MATCH. See doc/grid_export_tech_tariffs.md.
# solar_pvrooftop_small / _medium / _large: rooftop PV of the roof groups
# with small / medium / large roof faces (plant size classes of the feed-in
# tariff, see doc/pv_rooftop_feed_in_tariffs.pdf); used instead of
# solar_pvrooftop.
TECH_TARIFF_TECHS = (
    'solar_pvrooftop',
    'solar_pvrooftop_small',
    'solar_pvrooftop_medium',
    'solar_pvrooftop_large',
    'solar_pvalpine',
    'wind_power',
    'hydro_power',
    'anaerobic_digestion_chp',
    'wood_gasification_chp',
    'chp_gt',
    'gas_turbine_cp',
    'steam_turbine',
    'waste_to_energy',
    )

# Keys of an entry in grid_export -> tech_tariffs:
TECH_TARIFF_ENTRY_KEYS = (
    'tariff_mode', # 'const' (default) or 'file'
    'constant_tariff_CHFpkWh', # [CHF/kWh] used with 'const'
    'tariff_timeseries_filepath', # .feather or .npy, used with 'file'
    )

# Keys of tech_tariffs that stand for a part of a DEM technology: the DEM
# technology that must be deployed (all other keys are DEM technologies).
TECH_TARIFF_PARTS = {
    'solar_pvrooftop_small': 'solar_pvrooftop',
    'solar_pvrooftop_medium': 'solar_pvrooftop',
    'solar_pvrooftop_large': 'solar_pvrooftop',
    }

N_HOURS_YEAR = 365*24


def get_tech_tariff_dem_tech(tech):
    """
    DEM technology of a key of grid_export -> tech_tariffs (e.g.
    'solar_pvrooftop' for 'solar_pvrooftop_small').
    """
    return TECH_TARIFF_PARTS.get(tech, tech)


def load_timeseries(mode, constant_value, filepath, description):
    """
    Return an hourly timeseries of one year: a constant value (mode 'const')
    or the values of a file (mode 'file'; first column of a .feather file or
    a .npy array).

    Parameters
    ----------
    mode : str
        'const' or 'file'.
    constant_value : float
        Value used with mode 'const'.
    filepath : str
        Path of the file used with mode 'file'.
    description : str
        Description of the timeseries (used in error messages).

    Returns
    -------
    numpy array
    """
    if mode == 'const':
        return np.zeros(N_HOURS_YEAR) + constant_value
    elif mode == 'file':
        if filepath.endswith(".feather"):
            return pd.read_feather(filepath).to_numpy()[:N_HOURS_YEAR, 0]
        elif filepath.endswith(".npy"):
            return np.load(filepath)
        else:
            raise ValueError(f"Unknown file format for timeseries of {description}. Use feather or npy.")
    else:
        raise ValueError(f"Unknown mode for timeseries of {description}. Use 'const' or 'file'.")


def check_tech_tariffs(tech_tariffs):
    """
    Check the input grid_export -> tech_tariffs (feed-in tariffs of single
    technologies) and return it as a dict (None: empty dict).

    Each key is a technology of TECH_TARIFF_TECHS; each value a dict with
    the keys of TECH_TARIFF_ENTRY_KEYS ('tariff_mode' is optional, default
    'const').

    Raises
    ------
    ValueError
        If the input is not valid.
    """
    if tech_tariffs is None:
        return {}
    if not isinstance(tech_tariffs, dict):
        raise ValueError(
            "grid_export.tech_tariffs must be a dictionary with one entry per "
            f"technology (got {type(tech_tariffs).__name__})."
            )
    for tech, entry in tech_tariffs.items():
        name = f"grid_export.tech_tariffs.{tech}"
        if tech not in TECH_TARIFF_TECHS:
            raise ValueError(
                f"grid_export.tech_tariffs: unknown technology '{tech}'. "
                f"Allowed technologies: {list(TECH_TARIFF_TECHS)}."
                )
        if not isinstance(entry, dict):
            raise ValueError(
                f"{name} must be a dictionary with the keys "
                f"{list(TECH_TARIFF_ENTRY_KEYS)}."
                )
        unknown = [k for k in entry if k not in TECH_TARIFF_ENTRY_KEYS]
        if unknown:
            raise ValueError(
                f"{name}: unknown keys {unknown}. Allowed keys: "
                f"{list(TECH_TARIFF_ENTRY_KEYS)}."
                )
        mode = entry.get('tariff_mode', 'const')
        if mode == 'const':
            value = entry.get('constant_tariff_CHFpkWh')
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(
                    f"{name}: constant_tariff_CHFpkWh must be a number "
                    f"(tariff_mode 'const'), got {value!r}."
                    )
        elif mode == 'file':
            if not entry.get('tariff_timeseries_filepath'):
                raise ValueError(
                    f"{name}: tariff_timeseries_filepath is required for "
                    "tariff_mode 'file'."
                    )
        else:
            raise ValueError(
                f"{name}: unknown tariff_mode '{mode}'. Use 'const' or 'file'."
                )

    # A DEM technology and its parts cannot both have an own tariff (the
    # export of the same generation would be limited twice):
    for part, dem_tech in TECH_TARIFF_PARTS.items():
        if part in tech_tariffs and dem_tech in tech_tariffs:
            parts = [p for p in TECH_TARIFF_PARTS
                     if TECH_TARIFF_PARTS[p] == dem_tech and p in tech_tariffs]
            raise ValueError(
                f"grid_export.tech_tariffs: '{dem_tech}' and {parts} are both "
                f"set. Use either '{dem_tech}' (one tariff for all) or its "
                "parts (one tariff each)."
                )
    return dict(tech_tariffs)


class GridExport(TechCore):

    """
    Export technology: grid Export.

    Electricity is exported at the default feed-in tariff (tariff_mode,
    constant_tariff_CHFpkWh, tariff_timeseries_filepath). Technologies listed
    in tech_tariffs export at their own tariff instead (optimisation only):
    the export is split into the general exit (default tariff) and one exit
    per technology with its own tariff. All exits have the same CO2 intensity.
    See doc/grid_export_tech_tariffs.md.
    """

    def __init__(self, paths, tech_dict):

        """
        Initialise grid supply parameters.

        Parameters
        ----------

        tech_dict : dict
            Dictionary with technology parameters (subset of scen_techs).

        Returns
        -------
        n/a
        """

        super().__init__(tech_dict)

        self.paths = paths

        # Initialize properties:
        self.update_tech_properties(tech_dict)
        self.init_timeseries()
        # Carrier types:
        self.input_carrier = 'electricity'

        # Accounting:
        self._f_e = [] #f for feedin (total of all exits)
        self._f_e_default = [] # feed-in through the general exit (default tariff)
        self._f_e_tech = {} # feed-in through the exits of technologies with own tariff
        self._f_e_other = [] # part of the feed-in that is not in v_e_*_exp of a generator
        self._f_co2 = []

    def update_tech_properties(self, tech_dict):

        """
        Updates the grid supply technology properties based on a new tech_dict.

        Parameters
        ----------
        tech_dict : dict
            Dictionary with updated technology parameters.

        Returns
        -------
        None
        """
        self._kW_max = tech_dict['kW_max'] # Max electric capacity
        self._lifetime = tech_dict['lifetime']


        self._interest_rate = tech_dict['interest_rate']

        self._tariff_mode = tech_dict['tariff_mode']
        self._co2_intensity_mode = tech_dict['co2_intensity_mode']

        self._tariff_timeseries_filepath = tech_dict['tariff_timeseries_filepath']
        self._co2_intensity_timeseries_filepath = tech_dict['co2_intensity_timeseries_filepath']

        self._constant_tariff_CHFpkWh = tech_dict['constant_tariff_CHFpkWh']
        self._constant_co2_intensity = tech_dict['constant_co2_intensity']

        # Feed-in tariffs of single technologies (optional key):
        self._tech_tariffs = check_tech_tariffs(tech_dict.get('tech_tariffs', {}))

        self._capex = 0
        self._capex_one_to_one_replacement = 0
        self._maintenance_cost = 0

        self.__tech_dict = tech_dict

        # Scenarios update the properties after the initialisation (as in
        # GridSupply): reload the tariffs with the current timeframe, and add
        # zero feed-in for technologies that got an own tariff.
        if hasattr(self, '_tariff_timeseries'):
            n_hours = len(self._tariff_timeseries)
            self.init_timeseries()
            self._reduce_tariff_timeseries(n_hours)
            if hasattr(self, '_f_e_default'):
                n_f = len(self._f_e_default)
                self._f_e_tech = {
                    tech: self._f_e_tech.get(tech, np.zeros(n_f))
                    for tech in self._tech_tariffs
                    }

    def init_timeseries(self):

        #Price (default tariff):
        self._tariff_timeseries = load_timeseries(
            self._tariff_mode,
            self._constant_tariff_CHFpkWh,
            self._tariff_timeseries_filepath,
            'electricity prices'
            )

        #CO2 intensity (all exits):
        self._co2_intensity_timeseries = load_timeseries(
            self._co2_intensity_mode,
            self._constant_co2_intensity,
            self._co2_intensity_timeseries_filepath,
            'electricity co2 intensity'
            )

        #Prices of technologies with own feed-in tariff:
        self._tech_tariff_timeseries = {
            tech: self._load_tech_tariff(tech, entry)
            for tech, entry in self._tech_tariffs.items()
            }

    def _load_tech_tariff(self, tech, entry):
        """
        Return the hourly feed-in tariff [CHF/kWh] of a technology with own
        tariff (grid_export -> tech_tariffs -> tech). A relative
        tariff_timeseries_filepath is relative to root_dir; the file must
        contain at least 8760 values.
        """
        mode = entry.get('tariff_mode', 'const')
        filepath = entry.get('tariff_timeseries_filepath', '')
        name = f'grid_export.tech_tariffs.{tech}'
        if mode == 'file':
            root_dir = getattr(self.paths, 'root_dir', None)
            if not os.path.isabs(filepath) and root_dir is not None:
                filepath = os.path.join(root_dir, filepath)
            if not os.path.isfile(filepath):
                raise FileNotFoundError(
                    f"{name}: tariff file not found: {filepath}. A relative "
                    "tariff_timeseries_filepath is relative to root_dir."
                    )
        timeseries = load_timeseries(
            mode,
            entry.get('constant_tariff_CHFpkWh'),
            filepath,
            f'electricity prices ({name})'
            )
        if len(timeseries) < N_HOURS_YEAR:
            raise ValueError(
                f"{name}: the tariff file {filepath} has {len(timeseries)} "
                f"values; {N_HOURS_YEAR} (one year, hourly) are required."
                )
        return np.asarray(timeseries, dtype=float)[:N_HOURS_YEAR]

    def initialise_zero(self, n_days):
        n_hours = n_days*24
        zero_vals = np.zeros(n_hours)

        self._f_e = zero_vals.copy()
        self._f_e_default = zero_vals.copy()
        self._f_e_tech = {tech: zero_vals.copy() for tech in self._tech_tariffs}
        self._f_e_other = zero_vals.copy()
        self._f_co2 = zero_vals.copy()



    def update_df_results(self, df):
        df['f_e'] = self.get_f_e()
        df['f_e_other'] = self.get_f_e_other()
        df['f_co2'] = self.get_f_co2()

        # Split by exit (only if technologies have their own tariff):
        if len(self._tech_tariffs) > 0:
            df['f_e_default'] = self.get_f_e_default()
            for tech in self._tech_tariffs:
                df[f'f_e_{tech}'] = self.get_f_e_tech(tech)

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

        self._f_e = self._f_e[:n_hours]
        self._f_e_default = self._f_e_default[:n_hours]
        self._f_e_tech = {tech: f_e[:n_hours] for tech, f_e in self._f_e_tech.items()}
        self._f_e_other = self._f_e_other[:n_hours]
        self._f_co2 = self._f_co2[:n_hours]

        self._reduce_tariff_timeseries(n_hours)

    def _reduce_tariff_timeseries(self, n_hours):
        """Reduce the tariff and CO2 intensity timeseries to n_hours."""
        self._co2_intensity_timeseries = self._co2_intensity_timeseries[:n_hours]
        self._tariff_timeseries = self._tariff_timeseries[:n_hours]
        self._tech_tariff_timeseries = {
            tech: ts[:n_hours] for tech, ts in self._tech_tariff_timeseries.items()
            }

    def __compute_f_co2(self):
        self._f_co2 = self._f_e*self._co2_intensity_timeseries

    def add_f_e(self, f_e_new):
        self.update_f_e(f_e_new)

    def update_f_e(self, f_e_updated):
        """
        Set the total feed-in; all of it is exported through the general exit
        (default tariff).
        """
        self._f_e = np.array(f_e_updated)
        self._f_e_default = self._f_e.copy()
        self._f_e_tech = {
            tech: np.zeros(len(self._f_e)) for tech in self._tech_tariffs
            }
        self._f_e_other = self._f_e.copy() # until assigned to generators
        self.__compute_f_co2()

    def update_f_e_exits(self, f_e_default, dict_f_e_tech):
        """
        Set the feed-in per exit: general exit (default tariff) and exits of
        technologies with own tariff. The total feed-in is their sum.

        Parameters
        ----------
        f_e_default : array
            Feed-in through the general exit [kWh].
        dict_f_e_tech : dict of arrays
            Feed-in through the exit of each technology with own tariff [kWh];
            technologies of tech_tariffs that are missing are set to 0.
        """
        unknown = [tech for tech in dict_f_e_tech if tech not in self._tech_tariffs]
        if unknown:
            raise ValueError(
                f"Feed-in for technologies without own tariff: {unknown}."
                )
        self._f_e_default = np.array(f_e_default, dtype=float)
        n_hours = len(self._f_e_default)
        self._f_e_tech = {
            tech: np.array(dict_f_e_tech[tech], dtype=float)
            if tech in dict_f_e_tech else np.zeros(n_hours)
            for tech in self._tech_tariffs
            }
        self._f_e = self._f_e_default.copy()
        for f_e in self._f_e_tech.values():
            self._f_e = self._f_e + f_e
        self._f_e_other = self._f_e.copy() # until assigned to generators
        self.__compute_f_co2()

    def update_f_e_other(self, f_e_other):
        """
        Set the part of the feed-in that is not assigned to a generator with
        own export column (v_e_*_exp), e.g. from batteries. To be called
        after update_f_e() or update_f_e_exits().
        """
        if len(f_e_other) != len(self._f_e):
            raise ValueError("f_e_other must have the same length as f_e.")
        self._f_e_other = np.array(f_e_other, dtype=float)

    def create_techs_dict(self,
                          techs_dict, color,
                          resource_tariff_timeseries,
                          resource_co2_intensity_timeseries,
                          energy_scaling_factor,
                          header='grid_export',
                          name='Grid Export'):
        """
        Add an export tech (exit) to techs_dict. The general exit is
        'grid_export'; the exit of a technology with own tariff is
        'grid_export_<tech>' (see dem_calliope).
        """

        techs_dict[header] = {
            'essentials':{
                'name':name,
                'color':color,
                'parent':'demand',
                'carrier':'electricity',
                },
            'constraints':{
                "resource": 'inf',
                # 'energy_cap_max':self._kW_max / energy_scaling_factor if self._kW_max != 'inf' else 'inf',
                # "export_carrier": "electricity",
                # 'lifetime':self._lifetime
                },
            'costs':{
                'monetary':{
                    "om_con": resource_tariff_timeseries
                    # 'om_con': resource_tariff_timeseries, # [CHF/kWh]
                    },
                'emissions_co2':{
                    # 'om_con': resource_co2_intensity_timeseries
                    "om_con": resource_co2_intensity_timeseries
                    }
                }
            }

        return techs_dict

    def get_tariff_warnings(self, techs, import_tariff_timeseries, storages=()):
        """
        Check the feed-in tariffs of technologies with own tariff before an
        optimisation and return warning messages for:
        (1) hours in which the tariff is at or above the import tariff
            (grid_supply) of the same hour: exporting and re-importing would
            pay off;
        (1b) only if storages or flexible demands are part of the
            optimisation: hours in which the tariff is below the import
            tariff of the same hour, but at or above the lowest import tariff
            of the period. Electricity imported in cheap hours can be stored
            (or demand shifted to these hours), and the generation of the
            technology exported at its own tariff in other hours;
        (2) hours in which the tariff is below the default tariff: the
            technology exports through the general exit, its own tariff has
            no effect.

        Parameters
        ----------
        techs : list of str
            Technologies with own tariff that are part of the optimisation.
        import_tariff_timeseries : array or None
            Hourly tariff of grid_supply [CHF/kWh] (None: checks (1) and (1b)
            skipped).
        storages : list of str
            Storages and flexible demands that are part of the optimisation
            (empty: check (1b) skipped).

        Returns
        -------
        list of str
        """
        messages = []
        for tech in techs:
            tariff = np.asarray(self._tech_tariff_timeseries[tech], dtype=float)
            n_hours = len(tariff)
            name = f"grid_export.tech_tariffs.{tech}"

            if import_tariff_timeseries is not None:
                imp = np.asarray(import_tariff_timeseries, dtype=float)[:n_hours]
                diff = tariff[:len(imp)] - imp
                n = int(np.sum(diff >= 0))
                if n > 0:
                    messages.append(
                        f"{name}: the feed-in tariff is at or above the grid_supply "
                        f"tariff in {n} of {len(imp)} hours (max. {diff.max():.4f} "
                        "CHF/kWh above). In these hours, the optimiser can export "
                        f"the whole generation of {tech} and import electricity "
                        "for local use instead (see doc/grid_export_tech_tariffs.md)."
                        )

                if len(storages) > 0 and len(imp) > 0:
                    imp_min = imp.min()
                    hours = (diff < 0) & (tariff[:len(imp)] >= imp_min)
                    n = int(np.sum(hours))
                    if n > 0:
                        messages.append(
                            f"{name}: the feed-in tariff is below the grid_supply "
                            "tariff of the same hour, but at or above the lowest "
                            f"grid_supply tariff of the period ({imp_min:.4f} "
                            f"CHF/kWh), in {n} of {len(imp)} hours. With storage "
                            f"or flexible demand ({', '.join(storages)}), the "
                            "optimiser can import electricity in cheap hours and "
                            f"export the generation of {tech} at its own tariff "
                            "in these hours (see doc/grid_export_tech_tariffs.md)."
                            )

            default = np.asarray(self._tariff_timeseries, dtype=float)[:n_hours]
            diff = default - tariff[:len(default)]
            n = int(np.sum(diff > 0))
            if n > 0:
                messages.append(
                    f"{name}: the feed-in tariff is below the default tariff of "
                    f"grid_export in {n} of {len(default)} hours (max. "
                    f"{diff.max():.4f} CHF/kWh below). In these hours, {tech} "
                    "exports through the general exit at the default tariff; "
                    "its own tariff has no effect."
                    )
        return messages

    def get_f_e(self):
        self.len_test(self._f_e)
        return self._f_e

    def get_f_e_default(self):
        self.len_test(self._f_e_default)
        return self._f_e_default

    def get_f_e_tech(self, tech):
        self.len_test(self._f_e_tech[tech])
        return self._f_e_tech[tech]

    def get_f_e_other(self):
        self.len_test(self._f_e_other)
        return self._f_e_other

    def get_tech_tariff_techs(self):
        """Technologies with own feed-in tariff (grid_export -> tech_tariffs)."""
        return list(self._tech_tariffs)

    def get_tech_tariff_timeseries(self, tech):
        return self._tech_tariff_timeseries[tech]

    def get_f_co2(self):
        self.len_test(self._f_co2)
        return self._f_co2

    def update_f_e_i(self, i, val):
        # The change is assigned to the general exit:
        self.num_test(val)
        self._f_e_default[i] += float(val) - self._f_e[i]
        self._f_e_other[i] += float(val) - self._f_e[i]
        self._f_e[i] = float(val)

    def get_energy_costs(self):
        # Feed-in is remunerated, i.e. negative costs (as in the optimisation):
        revenue = np.sum(np.array(self._f_e_default)*self._tariff_timeseries)
        for tech, f_e in self._f_e_tech.items():
            revenue += np.sum(np.array(f_e)*self._tech_tariff_timeseries[tech])
        return -revenue

    def get_tariff_timeseries(self):
        return self._tariff_timeseries

    def get_co2_intensity_timeseries(self):
        return self._co2_intensity_timeseries
