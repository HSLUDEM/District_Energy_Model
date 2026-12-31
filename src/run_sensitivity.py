# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Sensitivity analysis with DEM: Morris screening and parameter sweeps.

Usage (from the 'src' directory; on a remote Linux machine preferably within
tmux/screen or with nohup, so that the study continues after logging out):

    python run_sensitivity.py morris  --config <file> --dry-run   list the runs
    python run_sensitivity.py morris  --config <file>             run the Morris screening
    python run_sensitivity.py sweeps  --config <file>             run the parameter sweeps
    python run_sensitivity.py analyse --config <file>             tables and charts of both

Config files (parameters, outputs, municipalities, DEM input):
    sensitivity_config_default.py   template: heating technologies 2050
    sensitivity_config_OREES.py     DEM/OREES study

Ctrl+C stops all runs; start the same command again to continue. The analysis
can be made at any time with the runs completed so far.
Documentation: doc/sensitivity_analysis.pdf
"""

import argparse
import sys

from sensitivity.config import load_study


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['morris', 'sweeps', 'analyse'])
    parser.add_argument('--config', required=True, help='Config file of the study.')
    parser.add_argument('--dry-run', action='store_true', help='Only list parameters, outputs and runs.')
    parser.add_argument('--jobs', type=int, help='Number of parallel runs (default: N_PARALLEL_RUNS).')
    parser.add_argument('--solver-threads', type=int, help='Solver threads per run (default: THREADS_PER_RUN).')
    args = parser.parse_args()

    study = load_study(args.config)
    if args.command == 'analyse':
        from sensitivity import analysis_morris, analysis_sweeps
        found = [module.analyse(study) for module in (analysis_morris, analysis_sweeps)]
        if not any(found):
            print(f"No runs found in {study.study_dir}.")
            return 1
        return 0

    from sensitivity.runner import run_study
    return run_study(study, args.command, args.jobs, args.solver_threads, args.dry_run)


if __name__ == '__main__':
    sys.exit(main())
