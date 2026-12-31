# VESTIGIA: Start Here

This repository contains several components and optional capabilities. Pick the job you want to do below; each route points to the guide that owns the actual procedure.

These instructions describe the current repository development tree. A tagged release or an installation from another revision may differ; check that installation's included documentation and release notes.

## Guided Windows setup preview

New to VESTIGIA and want to install it on Windows? Start here. You can follow these steps by clicking and double-clicking; you do not need to open PowerShell.

**What this preview does:** it installs the VESTIGIA Manager, then the Manager can install the pinned Runtime and MCP Server software. It does not create a resident Home, choose a provider, add credentials, or start resident services. Guided resident onboarding is still being built, so this is not yet a one-click path to a first conversation.

**Download and open the setup:**

1. Open the [Runtime CI runs on GitHub](https://github.com/ThorsDecree/eldritch-collab/actions/workflows/ci.yml?query=branch%3Amain).
2. Choose the newest run marked successful that was pushed to the main branch. A pull request run is not the field setup bundle.
3. In that run's Artifacts section, download the artifact named `vestigia-manager-bootstrap-<commit>`. The commit suffix only distinguishes this bundle from earlier runs; you do not need to copy or type it.
4. Open the downloaded ZIP in File Explorer and choose **Extract All**. In the new folder, open `README_FIRST.txt` first. For the ordinary install, find `VESTIGIA-Manager-Bootstrap.zip`, right-click it, and choose **Extract All** again.
5. Open the newly extracted `VESTIGIA-Manager-Bootstrap` folder. Double-click `Prepare-VESTIGIA.cmd`. Review the listed prerequisites and confirm only if you want the helper to install them. It checks for Python 3.11, Python 3.14, and Git. Automatic Python installation needs a currently supported Windows version with build 19044 or later; the helper explains if the Windows build is too old. If WinGet is unavailable, the helper may open Git for Windows' official download page so you can finish that prerequisite yourself.
6. Double-click `Start-VESTIGIA-Manager.cmd` in that same folder. Read the package, destination, and write summary. At the confirmation prompt, type `SET UP MANAGER` only if you want to install the Manager. Leave the console open while the local guided installer opens in your browser. Review and separately confirm source acquisition and installation there.

The `.cmd` files use PowerShell behind the scenes; you do not need to open PowerShell or type commands. The Manager bootstrap does ask you to type `SET UP MANAGER` at a confirmation prompt. That phrase approves the isolated Manager install; it is not a PowerShell command.

**Preview limits:** this is a development artifact, not a stable public Windows installer. GitHub keeps it for 30 days, and each successful main-branch CI run may produce a different bundle. If the download has expired, return to the workflow page and choose a newer successful main-branch run. A versioned, direct Windows download will be a separate release milestone.

**After installation:** the Manager reports which Runtime and MCP components were installed. Home creation/import, provider selection, credentials, and the first conversation remain separate setup work. The Manager does not silently configure any of them.

## I want my first private conversation

First-time Windows visitors should install the software using the guided preview above. The Manager currently stops before Home and provider setup; it does not claim that a first conversation is ready.

For the existing manual Runtime setup route, use the [Runtime setup guide](../VESTIGIA_Runtime/ELI5_SETUP.md). That guide preserves the source-based instructions and explains Home and provider setup. Its PowerShell steps are for the manual route, not required to open the Manager preview.

- For a manual component overview and other platforms, see the [Runtime README](../VESTIGIA_Runtime/README.md).
- You do not need Discord, MCP configuration, a tunnel, Mailroom, or another optional module to start with the Runtime.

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

- [VESTIGIA Manager quick start and reference](../VESTIGIA_Manager/README.md)
- [Runtime documentation](../VESTIGIA_Runtime/README.md)
- [MCP Server documentation](../VESTIGIA_MCP_Server/README.md)
- [Updater documentation](../VESTIGIA_Updater/README.md)
- [Operation Welcome Home roadmap](../WELCOME_HOME_ROADMAP.md)
- [Phase 0.1 inventory](OPERATION_WELCOME_HOME_INVENTORY.md)
- [Phase 1A configuration and environment preparation](OPERATION_WELCOME_HOME_1A_CONFIGURATION.md)
- [Composable deployment recipes](OPERATION_WELCOME_HOME_1C.2_DEPLOYMENT_RECIPES.md)

Keep credentials out of Git. If instructions for two revisions differ, follow the documentation shipped with the component revision you actually installed.
