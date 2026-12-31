VESTIGIA Manager — start here

This is a Windows development preview. You do not need to open PowerShell or type commands.

For an ordinary install, use the files inside VESTIGIA-Manager-Bootstrap.zip. The other files in this outer download are for Windows Sandbox rehearsal.

1. Right-click VESTIGIA-Manager-Bootstrap.zip and choose Extract All.
2. Open the new VESTIGIA-Manager-Bootstrap folder.
3. Double-click Prepare-VESTIGIA.cmd. Review the prerequisites and confirm only if you want the helper to install them. Python installation needs a currently supported Windows version with build 19044 or later.
4. Double-click Start-VESTIGIA-Manager.cmd. Check the package, destination, and write summary.
5. At the approval prompt, type SET UP MANAGER only if you want the isolated Manager installed. This phrase is an approval, not a PowerShell command. Leave the console open while the browser installer runs.
6. Review the plan, then confirm source acquisition and software installation separately in the browser.

This installs software only. It does not create a resident Home, choose a provider, add credentials, or start resident services. The current artifact is a time-limited CI preview, retained for 30 days. A stable one-click Windows release has not shipped yet.

Step-by-step guide:
https://github.com/ThorsDecree/eldritch-collab/blob/main/docs/START_HERE.md#guided-windows-setup-preview
