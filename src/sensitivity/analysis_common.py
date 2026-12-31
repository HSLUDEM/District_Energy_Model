# -*- coding: utf-8 -*-
"""
Created on Thu Dec 31 2026

@author: UeliSchilt
"""

"""
Common functions of the analyses: read the runs of a study, chart style.
"""

from pathlib import Path

import pandas as pd

from sensitivity.outputs import evaluate
from sensitivity.runner import MANIFEST_FILE, RUNS_DIR, read_json
from sensitivity.worker import STATUS_FILE

ANALYSIS_DIR = 'analysis'

# Chart style (light background):
SURFACE, INK, INK_SECONDARY, MUTED, GRID = '#fcfcfb', '#0b0b0b', '#52514e', '#898781', '#e1e0d9'
SERIES = '#2a78d6'
SEQUENTIAL = [[0.0, '#cde2fb'], [0.25, '#86b6ef'], [0.5, '#3987e5'], [0.75, '#1c5cab'], [1.0, '#0d366b']]
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


def file_name(text):
    return ''.join(c if c.isalnum() else '_' for c in text)

def load_runs(study, design):
    """
    Read all runs of a design.

    Returns
    -------
    manifest : dict
        Manifest of the design; None if the design has not been run.
    runs : pandas dataframe
        One row per run: run_id, municipality, case, group, status, the
        parameter values, 'morris' and 'sweep' (dict or None) and the outputs
        (NaN if the run is not completed).
    """
    folder = study.study_dir/design
    if not (folder/MANIFEST_FILE).exists():
        return None, None
    manifest = read_json(folder/MANIFEST_FILE)
    rows = []
    for run in manifest['runs']:
        run_dir = folder/RUNS_DIR/run['run_id']
        status = read_json(run_dir/STATUS_FILE) if (run_dir/STATUS_FILE).exists() else {'status': 'pending'}
        row = {**{k: run[k] for k in ('run_id', 'municipality', 'case', 'group')}, 'status': status['status'],
               **run['parameters'], 'morris': run.get('morris'), 'sweep': run.get('sweep')}
        if status['status'] == 'succeeded':
            row.update(evaluate(study.outputs, run_dir/status['attempt']))
        rows.append(row)
    runs = pd.DataFrame(rows)
    for name in study.outputs:
        if name not in runs:
            runs[name] = float('nan')
    print(f"\n{design}: {(runs['status'] == 'succeeded').sum()} of {len(runs)} runs completed.")
    return manifest, runs

def analysis_dir(study, design):
    folder = study.study_dir/design/ANALYSIS_DIR
    folder.mkdir(exist_ok=True)
    return folder

def write_table(table, path):
    table.to_csv(path, index=False, encoding='utf-8-sig')

def update_axes(fig, axis, row=None, col=None, **settings):
    """
    Update the x or y axes (all axes or those of one panel). Replaces
    fig.update_xaxes() and update_yaxes(): these are overwritten for all figures
    when district_energy_model.dem_output is imported (plotly 3 compatibility)
    and then only change the first panel.
    """
    for_each_axis = {'x': fig.for_each_xaxis, 'y': fig.for_each_yaxis}[axis]
    for_each_axis(lambda a: a.update(settings), row=row, col=col)

def style(fig, title, height):
    fig.update_layout(
        title=dict(text=title, font=dict(size=16, color=INK), y=1, yref='container', yanchor='top', pad=dict(t=20)),
        height=height,
        paper_bgcolor=SURFACE, plot_bgcolor=SURFACE,
        font=dict(family=FONT, color=INK_SECONDARY, size=12),
        margin=dict(l=60, r=30, t=90, b=60), showlegend=False,
        hoverlabel=dict(bgcolor=SURFACE, font=dict(family=FONT, color=INK)))
    update_axes(fig, 'x', gridcolor=GRID, linecolor=MUTED, zeroline=False, rangemode='tozero')
    update_axes(fig, 'y', gridcolor=GRID, linecolor=MUTED, zeroline=False, rangemode='tozero')
    fig.update_annotations(font=dict(size=13, color=INK))

def write_page(path, title, introduction, sections):
    """HTML page with sections: [(heading, [plotly figure, ...]), ...]."""
    html = [
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>',
        f'<style>body{{margin:16px;background:{SURFACE};color:{INK};font-family:{FONT}}}'
        'h1{font-size:20px;font-weight:600}h2{font-size:16px;font-weight:600;margin-top:32px}'
        f'p{{color:{INK_SECONDARY};font-size:14px;max-width:80ch}}a{{color:{INK_SECONDARY}}}</style></head><body>',
        f'<h1>{title}</h1><p>{introduction}</p>']
    if len(sections) > 1:
        html.append('<p>' + ' · '.join(f'<a href="#s{i}">{heading}</a>'
                                       for i, (heading, _) in enumerate(sections)) + '</p>')
    first = True
    for i, (heading, figures) in enumerate(sections):
        if heading:
            html.append(f'<h2 id="s{i}">{heading}</h2>')
        for fig in figures:
            html.append(fig.to_html(full_html=False, include_plotlyjs=first, default_width='100%',
                                    config={'responsive': True}))
            first = False
    html.append('</body></html>')
    Path(path).write_text('\n'.join(html), encoding='utf-8')
