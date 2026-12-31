# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Run the cases of a sensitivity study in parallel.

Every run is a separate process (worker.py). Results of a design ('morris' or
'sweeps') in <STUDY_DIR>/<design>/:
    study_manifest.json    all runs of the design and what they depend on
    study_results.csv      parameters, status and outputs of all runs
    study_events.jsonl     log of all starts and ends of runs
    runs/<municipality>__<case>/
        status.json        status of the last attempt
        attempt_<nnn>/     input, results and log file (run.log) of an attempt

The study can be stopped (Ctrl+C) and continued by starting it again: completed
runs are kept; failed, interrupted and missing runs are run. The design can be
extended (e.g. more trajectories, sweeps or municipalities). If the DEM code,
the DEM input or the definition of a parameter has changed, the runs would no
longer be comparable and the study stops with an error.

Memory: no run is started while the RAM usage of the system is at or above
RAM_LIMIT_PERCENT. If the limit is reached while runs are active, no further
runs are started and the most recently started runs are stopped, one after the
other, until the usage is below the limit. They are not restarted automatically.
"""

import csv
import datetime
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import psutil

from sensitivity.designs import combination
from sensitivity.outputs import SPEC_FILE, evaluate
from sensitivity.worker import STATUS_FILE, write_json

SRC_DIR = Path(__file__).resolve().parents[1]
MANIFEST_FILE = 'study_manifest.json'
RESULTS_FILE = 'study_results.csv'
EVENTS_FILE = 'study_events.jsonl'
RUNS_DIR = 'runs'
ATTEMPTS_KEPT_ON_RESUME = ('succeeded',)

POLL_SECONDS = 2
MAX_FAILURES_IN_A_ROW = 5 # then no further runs are started (e.g. no solver licence)
THREAD_VARIABLES = ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS')


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')

def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))

def ram_percent():
    """Used physical RAM of the system [%] (without cache and swap)."""
    return psutil.virtual_memory().percent

def _hash(*parts):
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part if isinstance(part, bytes) else json.dumps(part, sort_keys=True).encode())
    return digest.hexdigest()


# =============================================================================
# Plan
# =============================================================================

def code_version():
    """Hash of the code that determines the results of a run."""
    files = sorted((SRC_DIR/'district_energy_model').rglob('*.py'))
    files += [SRC_DIR/'sensitivity'/name for name in ('parameters.py', 'worker.py')]
    return _hash(*(part for f in files for part in (f.relative_to(SRC_DIR).as_posix().encode(), f.read_bytes())))

def dependencies(study):
    """What the results depend on, apart from the parameter values and solver threads."""
    return {
        'DEM code': code_version(),
        'DEM input': _hash(study.dem_config, study.master_data_suffix, study.hist_data_year,
                           study.current_year),
        'definition of the parameters': _hash({n: [p.kind, p.inputs] for n, p in study.parameters.items()}),
        'reference values': _hash(study.parameter_set.reference),
        'reference variants': _hash(study.reference_variants),
        }

def plan_runs(study, design):
    """List of all runs (dicts) of a design; the references of all municipalities first."""
    runs = []
    for municipality, bfs in study.municipalities.items():
        folder = ''.join(c if c.isalnum() else '_' for c in municipality)
        for case in study.cases(design):
            runs.append({'run_id': f"{folder}__{case['case']}", 'municipality': municipality, 'bfs': bfs, **case})
    if len({r['run_id'] for r in runs}) != len(runs):
        raise ValueError("Names of municipalities or runs are not unique.")
    return sorted(runs, key=lambda r: r['group'] not in ('reference', 'variant'))

def merge_with_manifest(folder, runs, depends_on, design):
    """
    Runs of the design incl. the runs of an existing study in folder.

    Raises an error if the existing runs are not comparable with the new ones.
    """
    path = folder/MANIFEST_FILE
    if not path.exists():
        return runs
    manifest = read_json(path)
    changed = [k for k, v in depends_on.items() if manifest['depends_on'].get(k) != v]
    if changed:
        raise ValueError(
            f"Changed since the study in {folder} was started: {', '.join(changed)}. The new runs would "
            "not be comparable with the existing ones. Choose a new STUDY_DIR.")
    known = {r['run_id']: r for r in manifest['runs']}
    for run in runs:
        if run['run_id'] in known and combination(known[run['run_id']]['parameters']) != combination(run['parameters']):
            raise ValueError(
                f"Run {run['run_id']} exists in {folder} with other parameter values (range, levels or seed "
                "changed). Choose a new STUDY_DIR.")
    new = [r for r in runs if r['run_id'] not in known]
    if design == 'sweeps':
        # Combinations of earlier runs are not repeated under another name:
        existing = {(r['municipality'], combination(r['parameters'])) for r in manifest['runs'] if 'variant' not in r}
        new = [r for r in new if 'variant' in r or (r['municipality'], combination(r['parameters'])) not in existing]
    return manifest['runs'] + new

def check_municipalities(study):
    import pandas as pd
    names = pd.read_feather(study.root_dir/'data'/'master_data'/'meta_data_general.feather',
                            columns=['GGDENR', 'Municipality']).set_index('GGDENR')['Municipality']
    for municipality, bfs in study.municipalities.items():
        if bfs not in names.index:
            raise ValueError(f"MUNICIPALITIES: BFS number {bfs} ({municipality}) not found in the DEM data.")
        if str(names.loc[bfs]).casefold() != municipality.casefold():
            raise ValueError(f"MUNICIPALITIES: BFS number {bfs} is {names.loc[bfs]}, not {municipality}.")


# =============================================================================
# Execution
# =============================================================================

class Runner:

    def __init__(self, study, design, jobs, threads):
        self.study, self.design = study, design
        self.jobs, self.threads = jobs, threads
        self.folder = study.study_dir/design
        self.depends_on = dependencies(study)
        self.runs = merge_with_manifest(self.folder, plan_runs(study, design), self.depends_on, design)
        self.position = {r['run_id']: i for i, r in enumerate(self.runs, 1)}
        self.active = []
        self.stop_reason = None # set if no further runs are to be started
        self.failures_in_a_row = 0

    # Files:

    def run_dir(self, run):
        return self.folder/RUNS_DIR/run['run_id']

    def status(self, run):
        path = self.run_dir(run)/STATUS_FILE
        return read_json(path) if path.exists() else {'status': 'pending'}

    def write_status(self, run, record):
        write_json(self.run_dir(run)/STATUS_FILE, record)
        with open(self.folder/EVENTS_FILE, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'run_id': run['run_id'], **record}, ensure_ascii=False) + '\n')

    def read_row(self, run):
        """Row of a run in study_results.csv."""
        record = self.status(run)
        row = {'run_id': run['run_id'], 'municipality': run['municipality'], 'case': run['case'],
               'group': run['group'], 'status': record['status'], 'runtime_min': record.get('runtime_min'),
               'error': record.get('error'), **run['parameters']}
        if record['status'] == 'succeeded':
            try:
                row.update(evaluate(self.study.outputs, self.run_dir(run)/record['attempt']))
            except ValueError as error:
                row['error'] = str(error)
                print(f"WARNING: {error}", flush=True)
        return row

    def write_results(self):
        columns = list(dict.fromkeys(c for row in self.rows.values() for c in row))
        tmp = self.folder/(RESULTS_FILE + '.tmp')
        with open(tmp, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            writer.writerows(self.rows.values())
        os.replace(tmp, self.folder/RESULTS_FILE)

    # Single runs:

    def start(self, run):
        attempt = 1 + max([int(p.name[-3:]) for p in self.run_dir(run).glob('attempt_[0-9][0-9][0-9]')], default=0)
        folder = self.run_dir(run)/f'attempt_{attempt:03d}'
        folder.mkdir(parents=True)
        config, special = self.study.run_input(run, run['bfs'], self.threads)
        write_json(folder/SPEC_FILE, {
            **run,
            'root_dir': str(self.study.root_dir),
            'hist_data_year': self.study.hist_data_year,
            'current_year': self.study.current_year,
            'master_data_suffix': self.study.master_data_suffix,
            'max_unmet_demand_kWh': self.study.max_unmet_demand_kwh,
            'special': special,
            'config': config,
            })
        record = {'status': 'running', 'attempt': folder.name, 'started': now(), 'solver_threads': self.threads}
        self.write_status(run, record)
        with open(folder/'run.log', 'w', encoding='utf-8') as log:
            process = subprocess.Popen(
                [sys.executable, '-u', '-m', 'sensitivity.worker', str(folder/SPEC_FILE)],
                stdout=log, stderr=subprocess.STDOUT, cwd=SRC_DIR, start_new_session=True,
                env={**os.environ, **{v: str(self.threads) for v in THREAD_VARIABLES}})
        self.active.append({'run': run, 'record': record, 'folder': folder, 'process': process,
                            'start': time.monotonic()})
        print(f"{time.strftime('%d.%m. %H:%M:%S')}  START      {run['run_id']} "
              f"({self.position[run['run_id']]}/{len(self.runs)})", flush=True)

    def finish(self, job, status=None, error=None):
        """Record the end of a run; status is given if the run is stopped by the runner."""
        process, record, run = job['process'], job['record'], job['run']
        if status is not None:
            _kill(process)
        code = process.wait()
        record.update(finished=now(), runtime_min=round((time.monotonic() - job['start'])/60, 2), exit_code=code)
        if status is not None:
            record.update(status=status, error=error)
        elif (job['folder']/STATUS_FILE).exists():
            record.update(read_json(job['folder']/STATUS_FILE))
        else:
            record.update(status='failed', error=f'Process ended without result (exit code {code}); see run.log.')
        self.active.remove(job)
        self.write_status(run, record)
        self.rows[run['run_id']] = self.read_row(run)
        self.write_results()

        if record['status'] == 'succeeded':
            self.failures_in_a_row = 0
        elif record['status'] == 'failed':
            self.failures_in_a_row += 1
            if self.failures_in_a_row >= MAX_FAILURES_IN_A_ROW and self.stop_reason is None:
                self.stop_reason = f"{self.failures_in_a_row} runs in a row have failed (see run.log of the runs)"
        done = sum(r['status'] == 'succeeded' for r in self.rows.values())
        print(f"{time.strftime('%d.%m. %H:%M:%S')}  {record['status'].upper():<10} {run['run_id']} "
              f"({record['runtime_min']:.1f} min; completed: {done}/{len(self.runs)})"
              + (f"\n    {record['error']}" if record.get('error') else ''), flush=True)

    # Study:

    def prepare(self):
        """Create or update the study folder; return the runs to be started."""
        config, special = self.study.run_input(self.runs[0], self.runs[0]['bfs'], self.threads)
        if json.loads(json.dumps(config)) != config:
            raise ValueError("The DEM configuration contains objects that cannot be saved (use numbers, "
                             "texts, lists and dicts with text keys only).")
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder/MANIFEST_FILE
        created = read_json(path)['created'] if path.exists() else now()
        write_json(path, {
            'design': self.design, 'created': created, 'updated': now(), 'depends_on': self.depends_on,
            'parameters': {n: {'kind': p.kind, 'inputs': p.inputs, 'low': p.low, 'high': p.high,
                               'reference': self.study.parameter_set.reference[n], 'label': p.label, 'unit': p.unit}
                           for n, p in self.study.parameters.items()},
            'runs': self.runs})
        self.rows = {run['run_id']: self.read_row(run) for run in self.runs}
        self.write_results()
        return [r for r in self.runs if self.rows[r['run_id']]['status'] not in ATTEMPTS_KEPT_ON_RESUME]

    def check_memory(self):
        """Stop the most recently started run if the RAM limit is reached (see module docstring)."""
        used = ram_percent()
        if used < self.study.ram_limit_percent or not self.active:
            return
        job = self.active[-1]
        self.stop_reason = (f"RAM limit reached ({used:.0f} % of the system RAM used, limit: "
                            f"{self.study.ram_limit_percent:.0f} %). Continue with fewer parallel runs (--jobs)")
        self.finish(job, 'aborted', f"Stopped by the runner: system RAM usage {used:.0f} %.")

    def execute(self):
        queue = self.prepare()
        print(f"{len(self.runs)} runs, {len(self.runs) - len(queue)} completed, {len(queue)} to be run: "
              f"{self.jobs} in parallel with {self.threads} solver threads each. Results: {self.folder}", flush=True)
        waiting = False
        try:
            while queue or self.active:
                if queue and self.stop_reason is None and code_version() != self.depends_on['DEM code']:
                    self.stop_reason = 'The DEM code has been changed while the study was running'
                if queue and self.stop_reason is not None:
                    print(f"\nNo further runs are started: {self.stop_reason}.\n"
                          f"Active runs: {len(self.active)}. Not started: {len(queue)}.\n", flush=True)
                    queue = []
                while queue and len(self.active) < self.jobs:
                    if ram_percent() >= self.study.ram_limit_percent:
                        if not waiting:
                            print(f"Waiting: system RAM usage at or above {self.study.ram_limit_percent:.0f} %.", flush=True)
                        waiting = True
                        break
                    waiting = False
                    self.start(queue.pop(0))
                time.sleep(POLL_SECONDS)
                self.check_memory()
                for job in list(self.active):
                    if job['process'].poll() is not None:
                        self.finish(job)
                    elif time.monotonic() - job['start'] > self.study.run_timeout_min*60:
                        self.finish(job, 'failed', f"Time limit of {self.study.run_timeout_min:g} min reached (RUN_TIMEOUT_MIN).")
        finally:
            # Interrupted (Ctrl+C, terminated) or error in the runner:
            for job in self.active:
                _kill(job['process'])
            for job in list(self.active):
                self.finish(job, 'interrupted', 'Stopped by the user; will be run again when the study is continued.')
        return self.report()

    def report(self):
        count = {}
        for row in self.rows.values():
            count[row['status']] = count.get(row['status'], 0) + 1
        print('\nRuns: ' + ', '.join(f'{n} {status}' for status, n in count.items()))
        print(f"Results: {self.folder/RESULTS_FILE}")
        if self.stop_reason:
            print(f"Stopped early: {self.stop_reason}.")
        return 0 if set(count) == {'succeeded'} else 1


def _kill(process):
    """Stop a run incl. the solver process (process group of the run)."""
    if process.poll() is None:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

def _lock(folder):
    """Prevent that the same study is run twice at the same time (not on Windows)."""
    try:
        import fcntl
    except ImportError:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(folder/'study.lock', 'w')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise RuntimeError(f"The study in {folder} is already running.") from None
    return handle

def _interrupt(signum, frame):
    raise KeyboardInterrupt

def print_plan(study, design, runner):
    """Overview of the study (--dry-run)."""
    print(f"Config file: {study.config_file}\nROOT_DIR:    {study.root_dir}\nResults:     {runner.folder}\n")
    print(f"Parameters ({len(study.parameters)}):")
    print('\n'.join('  ' + line for line in study.parameter_set.describe()))
    print(f"\nOutputs ({len(study.outputs)}):")
    print('\n'.join(f'  {name}: {output.title}' for name, output in study.outputs.items()))
    print("\nRuns:")
    for run in runner.runs:
        print(f"  {run['run_id']}: " + ', '.join(f'{n}={v:g}' for n, v in run['parameters'].items()))
    groups = {}
    for run in runner.runs:
        groups[run['group']] = groups.get(run['group'], 0) + 1
    print(f"\n{design}: {len(runner.runs)} runs for {', '.join(study.municipalities)} "
          f"({', '.join(f'{g}: {n}' for g, n in groups.items())})")
    print(f"{runner.jobs} runs in parallel with {runner.threads} solver threads each "
          f"({os.cpu_count()} CPUs; system RAM usage {ram_percent():.0f} %)")

def run_study(study, design, jobs=None, threads=None, dry_run=False):
    """
    Run a design of a study.

    Parameters
    ----------
    study : config.Study
    design : str
        'morris' or 'sweeps'.
    jobs, threads : int
        Number of parallel runs and solver threads per run (default: settings
        of the study).
    dry_run : bool
        Only print the runs.

    Returns
    -------
    int
        Exit code: 0 if all runs are completed.
    """
    jobs, threads = jobs or study.n_parallel_runs, threads or study.threads_per_run
    if jobs < 1 or threads < 1:
        raise ValueError("The number of parallel runs and solver threads must be at least 1.")
    check_municipalities(study)
    runner = Runner(study, design, jobs, threads)
    if len(runner.runs) > study.max_runs:
        raise ValueError(f"The design has {len(runner.runs)} runs (limit: MAX_RUNS = {study.max_runs}).")
    for note in study.parameter_set.notes:
        print('NOTE: ' + note)
    if jobs*threads > (os.cpu_count() or 1):
        print(f"NOTE: {jobs} runs x {threads} solver threads exceed the {os.cpu_count()} CPUs of this computer.")
    if dry_run:
        print_plan(study, design, runner)
        return 0

    lock = _lock(runner.folder)
    for name in ('SIGTERM', 'SIGHUP'): # also stop the runs if the runner is terminated
        number = getattr(signal, name, None)
        if number is not None and signal.getsignal(number) != signal.SIG_IGN: # e.g. nohup
            signal.signal(number, _interrupt)
    try:
        return runner.execute()
    except KeyboardInterrupt:
        print("\nInterrupted. Start the study again to continue.")
        return 130
    finally:
        if lock is not None:
            lock.close()
