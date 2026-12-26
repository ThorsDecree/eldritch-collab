# VESTIGIA: Start Here

This repository contains several components and optional capabilities. Pick the job you want to do below; each route points to the guide that owns the actual procedure.

These instructions describe the current repository development tree. A tagged release or an installation from another revision may differ; check that installation's included documentation and release notes.

## I want my first private conversation

On Windows, with Python 3.11 or newer and the Python Launcher installed, the simplest path is the Runtime's **Start VESTIGIA.cmd**. It prepares a local Runtime environment and opens the loopback-only browser doorway. On first run, the welcome page helps create or import a Home and configure a provider.

- Follow the detailed [Runtime setup guide](../VESTIGIA_Runtime/ELI5_SETUP.md).
- For a manual component overview and other platforms, see the [Runtime README](../VESTIGIA_Runtime/README.md).
- You do not need Discord, MCP, a tunnel, Mailroom, or another optional module for this local first conversation.

## I already have a Runtime Home

Use the Runtime setup guide's doctor section and the [Runtime diagnostics and recovery guide](../VESTIGIA_Runtime/docs/DIAGNOSTICS_AND_RECOVERY.md). For environment precedence, explicit env-file behavior, and the read-only MCP preflight, see [Runtime configuration](../VESTIGIA_Runtime/docs/CONFIGURATION.md).

A Home folder name is not necessarily its stable resident ID. Keep Homes and their records intact when replacing or updating component code.

## I want to connect a Runtime to MCP

See the [Composable deployment recipes](OPERATION_WELCOME_HOME_1C.2_DEPLOYMENT_RECIPES.md) for configuration ownership, sample profiles, and the difference between Runtime Archive context and MCP deployment tools.

First decide whether you need a private local Runtime-to-MCP connection or the Windows suite pilot launcher:

- For a Runtime's private stdio connection, follow the [Runtime MCP Archive client guide](../VESTIGIA_Runtime/docs/MCP_ARCHIVE_CLIENT.md) and [suite configuration guide](OPERATION_WELCOME_HOME_1A_CONFIGURATION.md). This route requires the MCP package in the Runtime's Python environment and an explicit deployment profile with its required absolute paths and deployment ID. Configure the exact resident binding when Mailroom is enabled. A tunnel is not required for this local stdio route.
- For the repository's Windows combined pilot launcher, see [Start a Windows pilot](../README.md#start-a-windows-pilot) and the [suite configuration guide](OPERATION_WELCOME_HOME_1A_CONFIGURATION.md). This route expects an existing Home, Runtime environment file, and tunnel profile; it is a pilot launcher, not a guided installer.
- For a standalone MCP deployment, begin with the [MCP Server setup guide](../VESTIGIA_MCP_Server/README.md#setup).

## I want an optional module

Set up the base Runtime or MCP path first, then use the module's own guide:

- [Mailroom](../VESTIGIA_MCP_Server/docs/MAILROOM.md) — opt-in email tools. Account enrollment, provider scopes, resident grants, Runtime policy, and send authorization are separate steps.
- [Porchlight](../VESTIGIA_MCP_Server/docs/PORCHLIGHT.md) — explicit resident sharing through a local browser extension and loopback bridge.
- [Lanternslide](../VESTIGIA_MCP_Server/docs/LANTERNSLIDE.md) — explicit image catalog and retrieval tools for configured Archive sources.

Modules do not become authorized merely because they are installed. Their own deployment settings and permission checks still apply.

## I want to update existing installations

Use the [VESTIGIA Updater guide](../VESTIGIA_Updater/README.md). Preview first, inspect the selected component plan, and close the relevant processes before applying. The updater preserves Homes, environment files, credentials, state, profiles, launchers, and virtual environments outside its managed update set.

## Something is not working

Use the [symptom-led troubleshooting and recovery guide](OPERATION_WELCOME_HOME_1C.3_TROUBLESHOOTING.md) for Runtime, MCP, Mailroom, updater, and post-restart problems. It starts with read-only checks and points to the component guide that owns each repair.

## I want the complete documentation map

- [Runtime documentation](../VESTIGIA_Runtime/README.md)
- [MCP Server documentation](../VESTIGIA_MCP_Server/README.md)
- [Updater documentation](../VESTIGIA_Updater/README.md)
- [Operation Welcome Home roadmap](../WELCOME_HOME_ROADMAP.md)
- [Phase 0.1 inventory](OPERATION_WELCOME_HOME_INVENTORY.md)
- [Phase 1A configuration and environment preparation](OPERATION_WELCOME_HOME_1A_CONFIGURATION.md)
- [Composable deployment recipes](OPERATION_WELCOME_HOME_1C.2_DEPLOYMENT_RECIPES.md)

Keep credentials out of Git. If instructions for two revisions differ, follow the documentation shipped with the component revision you actually installed.
