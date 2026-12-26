# VESTIGIA Updater

New to the suite? Start with the [repository Start Here guide](../docs/START_HERE.md). This Windows updater manages updates for configured existing installations; it does not create or adopt Homes or configure modules. For symptom-led checks across Runtime, MCP, Mailroom, and update recovery, see the [suite troubleshooting guide](../docs/OPERATION_WELCOME_HOME_1C.3_TROUBLESHOOTING.md).

This Windows updater compares ZIP style VESTIGIA Runtime and MCP installations with the configured GitHub branch. `Preview-Updates.cmd` shows the plan without writing or starting processes. `Update-and-Start.cmd` asks for the exact word `UPDATE`, saves backups, applies conflict free component plans, and opens configured launchers.

Copy this folder to a private updater directory. Edit `instances.json` to name only installations you administer. Set each `root` to the installed component directory and each launcher path to an existing launcher. The included Runtime launcher is a placeholder for one resident Home. Rename it to a Windows safe name such as `Start-Alice-Runtime.cmd`, update the matching `launchers.path`, and set `HOME_DIR` to that resident's Home.

The updater identifies a source baseline from the component's installed `src` files, then plans a three way update against the target branch. If no baseline matches, the preview reports the closest revision and up to twelve differing source paths. Review those files before applying a normal update. An explicit force mode is available for installations whose managed source no longer matches any upstream baseline.

The update set covers tracked software and documentation areas. Homes, `.env` files, credentials, state, tunnel profiles, launchers, and virtual environments stay outside it. Local additions are preserved. Conflicting edits, dependency changes, links, running processes, and incomplete prior recoveries stop that component.

Requires Git, network access, and Python with the updater dependencies. The updater uses a private cache beside this script. Preview first, close the selected instances, and inspect its printed plan before confirming an update.

## Explicit force update

Use `Preview-Force-Updates.cmd --instance resident-runtime` to preview one selected instance. Use `Force-Update-and-Start.cmd --instance resident-runtime` to apply that plan and open its configured launcher. Omit `--instance` to select every configured installation. The updater asks for `FORCE UPDATE` before it writes or launches.

Force mode replaces files that are present in the target upstream managed tree and backs up each replaced file. It preserves local-only files and does not guess which files to delete when the old baseline is unknown. Python dependency metadata and requirement files must already match the target. Running processes, links, and unfinished recovery records continue to stop the operation. Review the force preview before confirming because local edits to managed files will be replaced.
