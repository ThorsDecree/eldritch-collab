# VESTIGIA Updater

This Windows updater compares ZIP style VESTIGIA Runtime and MCP installations with the configured GitHub branch. `Preview-Updates.cmd` shows the plan without writing or starting processes. `Update-and-Start.cmd` asks for the exact word `UPDATE`, saves backups, applies conflict free component plans, and opens configured launchers.

Copy this folder to a private updater directory. Edit `instances.json` to name only installations you administer. Set each `root` to the installed component directory and each launcher path to an existing launcher. The included Runtime launcher is a placeholder for one resident Home. Rename it to a Windows safe name such as `Start-Alice-Runtime.cmd`, update the matching `launchers.path`, and set `HOME_DIR` to that resident's Home.

The updater identifies a source baseline from the component's installed `src` files, then plans a three way update against the target branch. If no baseline matches, the preview reports the closest revision and up to twelve differing source paths. Review those files before editing the baseline or applying a manual repair. The updater has no force option because a forced baseline can overwrite unreviewed local changes.

The update set covers tracked software and documentation areas. Homes, `.env` files, credentials, state, tunnel profiles, launchers, and virtual environments stay outside it. Local additions are preserved. Conflicting edits, dependency changes, links, running processes, and incomplete prior recoveries stop that component.

Requires Git, network access, and Python with the updater dependencies. The updater uses a private cache beside this script. Preview first, close the selected instances, and inspect its printed plan before confirming an update.
