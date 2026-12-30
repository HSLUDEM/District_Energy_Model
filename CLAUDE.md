# CLAUDE.md — Development Instructions

## 1. General Working Principles

- **Never commit or push changes without explicit instructions from the user.** This applies to all branches and Git worktrees.
- Do not make assumptions about modelling methods, physical relationships, input data, parameters, expected behaviour or implementation details.
- If information, specifications, data or documents are missing or ambiguous, stop and ask the user for clarification before proceeding.
- Never invent missing information or silently introduce assumptions.
- Before modifying existing functionality, inspect the relevant code, documentation and tests to understand the current behaviour.
- Keep changes focused on the requested task. Do not modify unrelated functionality or files.
- Explain relevant technical decisions and identify limitations or unresolved questions.
- Use British English
- You may read and work across all folders of the workspace: `District_Energy_Model` (`~/GitHub/District_Energy_Model`), `DEM_pre_processing` (`~/GitLab/edge/DEM_pre_processing`) and `DEM_post_processing` (`~/GitLab/edge/DEM_post_processing`).

## 2. Scientific and Modelling Documentation

Every new feature or modification affecting modelling functionality must be documented in two distinct parts.

### 2.1 Concept and Modelling Method

Explain the concept and underlying modelling methodology independently of the software implementation. This part is saved in the `doc/` folder of the respective repository.

The documentation must:
- Describe the purpose and scope of the feature.
- Explain the underlying physical, mathematical or energy-system concepts.
- Define relevant equations, variables, parameters, constraints and assumptions.
- Explain the modelling logic and calculation procedure.
- Describe how the feature interacts with other components of the energy system model.
- State applicable limitations and conditions of validity.

**Writing requirements:**
- Use scientific publication style.
- Write in clear, precise academic English.
- Use LaTeX for equations, mathematical notation and technical descriptions.
- Make the explanation understandable without requiring access to the source code.
- Do not describe software functions or implementation details in this section.

### 2.2 Code Implementation

In a separate section, explain how the concept and modelling method are implemented in the code.

Include:
- Relevant modules, files, classes and functions.
- Data flow and processing steps.
- Input and output variables and their formats.
- Relevant configuration parameters and default values.
- Model constraints, equations and calculations as implemented.
- Dependencies on other model components.
- Relevant implementation decisions and limitations.

The implementation documentation must reflect the actual code. Do not document intended behaviour as implemented behaviour unless it has been verified.

## 3. Feature Documentation

- Every new feature must have corresponding documentation before it is considered complete.
- Update existing documentation whenever a feature is corrected, modified or extended.
- Ensure that the scientific description and code implementation remain consistent.
- Do not leave outdated descriptions, equations, parameter definitions or examples in the documentation.
- Include references to scientific literature and relevant data sources where appropriate.
- Follow the existing documentation structure and naming conventions of the repository.

## 4. Testing and Validation

- Run relevant tests after every code modification.
- For changes affecting optimisation or energy-system modelling, run full-year optimisations covering 8,760 hours.
- Tests using only a short time horizon are not sufficient to validate full-year optimisation behaviour.
- Where applicable, test across different municipalities, scenarios and configurations to identify unintended effects.
- Check solver status, feasibility, objective values, energy balances and relevant output variables.
- Compare results with the previous implementation or an appropriate reference case when validating a correction.
- Report tests that could not be executed, including the reason.
- Never claim that a feature or fix has been validated if the relevant tests have not been completed successfully.

If a full-year optimisation cannot be executed because of missing data, computational limitations or other constraints, inform the user and explain what remains unverified.

### 4.1 Working in a New Git Worktree

A new worktree does not contain the Git-ignored local files. You may read the `data/`, `config/`, `doc/` and `OREES_study_root_dir/` folders of the main `District_Energy_Model` worktree (`~/GitHub/District_Energy_Model`).

- **Never modify, overwrite or delete files in these folders of the main worktree** when working in another worktree.
- **Input data:** Symlink the input folders (`master_data`, `electricity`, `heat`, `tech_solar_pv`, `tech_wind_power`, `weather_data`) from the main worktree into the worktree's `data/` folder instead of copying them.
- **Cache:** Create `data/community_data/` in the worktree as a real, empty folder. Do not symlink it, because simulation runs write to it.
- **OREES study:** `OREES_study_root_dir/` is a separate root folder with its own `data/` and `results/`. For OREES tests, create it in the worktree and apply the same rules to its `data/` folder; also symlink `national_generation`. Create `results/` as a real folder and never symlink it.
- **Configuration files:** Copy the Git-ignored configuration files required for testing into the worktree's `config/` folder. Do not symlink them. Do not overwrite files that are tracked by Git in the worktree.
- **Documentation:** Write new or updated documentation in the worktree's `doc/` folder. To update a Git-ignored document, first copy it from the main worktree.
- **Changes to input data:** If a test requires modified input data, replace the corresponding symlink with a copy in the worktree and modify only the copy.
- Keep all test outputs inside the worktree.
- State in the completion report which data and configuration files from the main worktree were used.

### 4.2 Memory Monitoring and Optimisation Resource Limits

- **Monitor system-wide RAM usage continuously** when running computationally intensive tasks, particularly energy-system optimisations and simulations.
- Before starting an optimisation, check the currently available system memory.
- Do not start an optimisation if system RAM usage is already at or above **85%**.
- During optimisation, monitor memory usage regularly.
- **Abort running optimisation processes if system RAM usage reaches or exceeds 85%.** Terminate the relevant optimisation process cleanly where possible.
- Do not terminate unrelated processes or other agents' optimisation runs without explicit authorisation.
- After aborting an optimisation, report the reason, the observed memory usage and the affected process.
- Do not automatically restart an aborted optimisation. First assess the cause of the memory pressure and inform the user.
- When running multiple agents or optimisation processes in parallel, account for their combined memory consumption. Avoid starting additional optimisations if doing so risks exceeding the memory threshold.
- Distinguish between physical RAM usage and swap usage. Do not treat swap space as additional available physical RAM.

## 5. Bug Fixing and Documentation

Every bug fix must have its own documentation file saved in the repository's `doc/bug_fixing/` directory.

Use descriptive filenames, preferably including the date and a short description.

Example:

`bug_fixing/2026-12-29_fix_pv_feed_in_calculation.md`

Each document must contain the following sections:

### 5.1 Bug Description
- Describe the identified problem.
- Explain how and under which conditions it occurs.
- Identify the affected model components.

### 5.2 Behaviour Before the Fix
- Explain how the model behaved before the correction.
- Describe the incorrect calculation, logic or output.
- Include relevant examples or numerical results where available.

### 5.3 Root Cause
- Explain why the problem occurred.
- Identify the relevant code and modelling logic.
- Distinguish between conceptual or modelling errors and implementation errors.

### 5.4 Correction
- Explain what was changed.
- Describe the corrected modelling logic.
- Identify the modified files, functions and relevant parameters.

### 5.5 Behaviour After the Fix
- Explain the expected and verified behaviour after the correction.
- Include numerical comparisons where meaningful.
- Explicitly describe the difference between the previous and corrected behaviour.

### 5.6 Testing and Validation
- Describe the tests performed.
- Include full-year optimisation results where applicable.
- Document the tested scenarios, municipalities and configurations.
- Report any remaining limitations or unverified aspects.

### 5.7 Related Documentation
- List the feature documentation and other files updated as part of the correction.

A bug fix is not complete until its documentation has been created and the relevant existing feature documentation has been updated.

## 6. Development Workflow

Follow this workflow when implementing a new feature or correcting existing functionality:

1. **Inspect:** Review the relevant code, documentation, tests and available specifications.
2. **Clarify:** Identify missing information or ambiguities. Ask the user before making assumptions.
3. **Plan:** Explain the proposed modelling and implementation approach.
4. **Implement:** Make the required code changes while keeping them focused.
5. **Document:** Update the scientific methodology and code implementation documentation.
6. **Test:** Run relevant tests, including full-year optimisations where applicable.
7. **Validate:** Assess the results and compare them with expected or previous behaviour.
8. **Report:** Summarise the changes, documentation updates, tests and remaining limitations.

Do not skip steps without explaining why they are not applicable.

## 7. Completion Report

When completing a task, provide a concise report covering:

- **Changes:** What was implemented or corrected.
- **Modelling:** Any changes to the underlying methodology or model logic.
- **Documentation:** Which documentation files were created or updated.
- **Testing:** Which tests and full-year optimisations were executed and their results.
- **Limitations:** Any remaining uncertainties or unverified behaviour.

**Git policy:** Do not commit or push changes unless explicitly instructed by the user.
