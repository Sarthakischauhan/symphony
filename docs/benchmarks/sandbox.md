# Sandbox timings

No timings have been recorded yet. Producing them starts real E2B sandboxes, so it needs an E2B account.

## What is measured

| Step | From | To |
| --- | --- | --- |
| Cold start and clone | The request for a new sandbox | The repository is cloned and its starting commit recorded |
| Time to first output byte | Sending `echo ready` to a running sandbox | Its first output reaches the harness |
| Diff | Asking for the session's changes, with one changed file | The parsed diff |
| Pause | Asking E2B to pause the sandbox | E2B confirms it |
| Resume to first output byte | Reconnecting to the paused sandbox | The first output of `echo ready` reaches the harness |

Timings include the network between the harness and E2B, so run the benchmark on the machine that will host the harness.

## Run it

```sh
export E2B_API_KEY=...
uv run python -m coding_agent.sandbox.template
uv run python bench/sandbox.py --runs 10
```

The script deletes each sandbox it starts and prints a table with the date, template, repository and number of runs. Paste that table here, and add the host's location and machine type.
