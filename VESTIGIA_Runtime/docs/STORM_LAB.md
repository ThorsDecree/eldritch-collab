# Synthetic bell delivery storm lab

This is an initial process and fake-network test rig for bell delivery. It runs
an isolated **synthetic home**, claims a synthetic one-shot bell, opens a
fake-provider Runtime turn, and uses the real `deliver_bell_output` receipt
path to deliver text to an independent loopback HTTP observer. It does not use
the real Discord client, an MCP tunnel, a real provider, or real resident data.

From `VESTIGIA_Runtime`, with the Runtime and its test dependencies installed:

```sh
python -m pytest -q tests/test_storm_lab.py
python tests/storm_lab.py kill_after_receive
```

The second command prints a JSON evidence bundle.

To view exported results, open `docs/storm-lab-dashboard.html` locally in a
browser and choose one or more JSON reports. For example, in PowerShell:

```powershell
python tests/storm_lab.py control | Set-Content -Encoding UTF8 evidence.json
```

Keep the HTML file beside its `storm-lab-assets` directory so the portraits
load offline. Open multiple reports to compare receiver counts, Runtime
acknowledgements, and canary hashes. Each report also has an expandable JSON
record. **Show two examples** adds illustrative control and dropped-acknowledgement
reports. **Clear reports** empties the page. Evidence stays in the browser tab.

The rig supports these scenarios:

| Scenario | Checkpoint | Expected observation |
|---|---|---|
| `control` | Fake receiver returns an acknowledgement | One observed message; completed delivery with matching acknowledgement. |
| `drop_ack` | Receiver records the message and closes the local connection | One observed message; uncertain delivery and no acknowledgement. |
| `kill_before_send` | Worker is killed after send intent, before opening the connection | No observed messages; uncertain delivery. |
| `kill_after_receive` | Worker is killed after the receiver records the message, before it replies | One observed message; uncertain delivery and no acknowledgement. |

The controller's independent fake endpoint stores the observed synthetic
messages while the worker runs. After the worker ends, the controller reopens
the SQLite database and compares the delivery record, the due list, and the
hashes of one preexisting synthetic canary file. Output is synthetic and may be
redirected to a file if an operator wants to retain it. Temporary homes are
removed after the output is assembled.

## Boundaries

- The worker inherits a minimal environment without provider keys, Discord
  tokens, or proxy settings; the fake endpoint binds to `127.0.0.1` with an
  ephemeral port. The URL is constructed inside the worker and the HTTP client
  disables ambient proxies. No configuration path or target URL is accepted.
- This is **not an OS sandbox or firewall**. The processes have the current
  user's filesystem and network privileges. For stronger isolation run it in a
  disposable, network-restricted VM. Never point it at production material.
- These are controlled local connection drops and process termination, not a
  system-wide network outage or power cut. A reopened database connection and
  an empty due query do not establish that a restarted Discord scheduler will
  not retry; that remains a separate end-to-end test.
- The bell is explicitly claimed at its scheduled time by the test worker;
  unattended scheduler polling, restart and delivery are not exercised.
- Only one synthetic text delivery and one untouched canary are checked. The
  rig does not test interrupted writes, multipart delivery, backup/restore,
  model approval, identity continuity, or the real four-field acceptance
  record. It does not certify Vex's pilot or the security of resident isolation.
- A controller crash can lose its in-memory fake-endpoint evidence before JSON
  output. No immutable ledger or power-loss durability is claimed.
