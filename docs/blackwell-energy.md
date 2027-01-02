# Blackwell energy operator

This mode is off by default. It accepts a single private llama-server and a single
GPU meter. It never opens a tunnel, fetches weights, starts an exporter, sends
work to the normal Ollama pool, or runs embeddings, RAG or a CPU substitute.

## Prerequisites

* Run the operator only in a trusted network namespace. Provide two dedicated
  loopback forwards to the same approved host over authenticated SSH with a
  verified host key. A listener alone proves neither its destination nor the
  identity of the weights. The operator's deployment must have access to both
  forwards. A laptop listener is invisible to a remote Space.
* Confirm that the server is using the selected GPU. Independently verify the
  model file digest on the host against the approved release and check the ID
  advertised by `GET /v1/models`. These are separate checks. This client can
  check only the digest format and the advertised ID over the forwards.
* Use `box-scripts/omen_joule_exporter.py` on loopback with NVML counters,
  `OMEN_ENGINE_NAME=blackwell-primary`, peer aggregation off, and synchronized
  clocks. Allow two successful polls before probing. Set the exporter’s
  `SZL_METER_HMAC_AUDIENCE` to the **client-side** origin
  `http://127.0.0.1:<meter-forward-port>`. Provision its client key through
  `SZL_METER_HMAC_CLIENT_KEYS`. In the operator secret store configure the
  matching origin entry in `SZL_METER_HMAC_TARGETS` with fields `client_id` and
  `key_hex` as defined in `szl_meter_access.py`. HMAC authenticates the GET
  request. The trusted forward protects the response and the chat transport.

## Read-only operator check

Run `python -B -m tools.check_blackwell_operator` from the checkout in the
operator environment. With only `A11OY_BLACKWELL_MODEL_ID` set, it compares
the configured alias with the restricted gateway route for the fixed operator
prompt. This default path performs no HTTP calls. A mismatch stops the check.
Reconcile the approved release and the actual served model before continuing.
Do not substitute an eligible alias for different weights.

In `szl.blackwell-operator-check/v1` reports, `model_id_status` distinguishes an
unset or empty model ID (`MISSING`, equivalent to `MODEL_ID_MISSING` on the
public route with the same configuration) from an invalid ID. `INVALID` includes whitespace
and path-shaped values. `VALID_FORMAT` checks syntax only. It cannot establish
a route match, loaded weights or permission to run. Detected configuration changes
clear the observation to `NOT_CHECKED`. The v1 route check still reports
`MODEL_ID_INVALID` for both empty and malformed IDs. The CLI never prints the ID.

For a single offline check of all six activation settings, run
`python -B -m tools.check_blackwell_operator --configuration`. The command
reports all local errors in `configuration_errors` and the independent route
comparison in `route_result`. For example, a valid alias can fail the route
comparison while a missing digest and invalid ports also need correction.
Exit 0 with `CONFIGURATION_ONLY` means the settings pass the worker's format
checks and the alias matches the restricted route. If settings differ between
the two reads, the check returns `CONFIGURATION_CHANGED` and exits 2.
This mode makes no network requests. It cannot verify weights, the target GPU,
forward destinations, meter credentials or execution policy. Run it separately
from `--probe`.

On the model host, run `python -B -m tools.check_blackwell_operator --model-file /absolute/path/to/model.gguf`
from a trusted source checkout. Supply the model ID and SHA-256 from the approved
release through the existing operator environment. This optional mode checks
the restricted catalog selection and streams one local regular file. Pass the
actual file, since the final path component cannot be a symlink. The command
does not contact a forward, fetch weights, start inference or emit a receipt.
It reads up to the initial file size, so schedule large reads outside active work.

`FILE_DIGEST_MATCH_ONLY` means the file matched the supplied digest at check time.
The source of the digest, the file used by the running server, and the identity
of the device remain independent checks. The report leaves `artifact_verified`
and `production_ready` false. A changed file or changed configuration requires a
fresh check. Never derive the expected digest from the file under test. The
[llama.cpp server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
supports configurable aliases. Separate the byte comparison from the
[release provenance check](https://slsa.dev/spec/v1.2/verifying-artifacts).

### Check the listener and a single GGUF on the model host

Use a trusted checkout on the host that serves the file. Supply the independently
approved `A11OY_BLACKWELL_MODEL_ID` and `A11OY_BLACKWELL_MODEL_SHA256` and the
dedicated loopback llama.cpp port in `A11OY_BLACKWELL_FORWARD_PORT` for this
command only. Leave the operator disabled. Use a canonical absolute path visible
under the same name to both processes. Exclude symlinks and split GGUF files.

```sh
python -B -m tools.check_blackwell_operator --listener-file /absolute/path/to/model.gguf
```

The check reads `/v1/models` and `/props` before and after streaming the file.
The listener must report one catalog ID, no other aliases, the same
`model_alias` and the exact `model_path`. An unavailable field, an oversized
response or any mismatch stops the check. Keep the command line private.
The JSON report omits paths, identifiers, port numbers and digests.

`LISTENER_FILE_MATCH_ONLY` records two consistent observations around a local
digest match. It cannot establish continuous identity between requests, validate
the complete GGUF format, prove which bytes are in GPU memory or authorize
inference. Verify release provenance independently and retain all enrollment,
meter, governance and receipt requirements. Run outside active jobs to limit I/O.

### Compare a captured model inventory offline

Before changing either the operator or the model server, feed one complete
`GET /v1/models` response from the verified private listener to the CLI.
Keep the response private. Use a trusted checkout in the intended operator
environment and leave any missing model setting unset.

```sh
python -B -m tools.check_blackwell_operator --inventory-stdin < private-inventory.json
```

The command reads up to 65,537 bytes from standard input. Input must end at
EOF and fit in 65,536 bytes. It uses the worker's single-model and alias rules,
then compares the observed ID independently with the local setting (`pin`) and
the restricted catalog selection (`observed_route`). A missing pin and a
route mismatch can appear together. Resolve the release identity before
setting the pin. Never derive a pin from the captured name.

Exit 0 with `INVENTORY_MATCH_ONLY` means both name comparisons matched.
Exit 2 means at least one comparison failed or could not be made. The command
does no network I/O, contacts no meter and grants no authority. A capture
can be stale or fabricated. It cannot verify a running server, the loaded
weights, a remote deployment or the source of the response. The live
governance and authenticated enrollment checks below still apply.

### Check the operator settings

Before testing the forwards, run
`python -B -m tools.check_blackwell_operator --preflight` in the operator
environment. This offline check reports configuration errors, the restricted
route, dedicated trust root, governance switch and meter client configuration.
It prepares and discards a local GET signature for the exact meter origin.
Invalid or shared meter ports skip that step. No header leaves the process.
The setting `ENABLED` describes the governance switch only. The full policy
decision, inventory and live meter remain `NOT_CHECKED`.

Exit 0 with `PREFLIGHT_ONLY` means the local checks passed. Exit 2 reports
the first blocker alongside the individual observations. Resolve those
blockers before proceeding. Both network probes check local signing before
contacting inventory and discard observations on detected configuration
changes. A local signature cannot prove that the exporter accepts the key.

After independently verifying the artifact and both forwards, use
`python -B -m tools.check_blackwell_operator --probe`. It requires the explicit
configuration below, runs the full governance decision without emitting a
receipt, then checks inventory and an authenticated meter GET. Exit 2 means a
check blocked. Exit 0 applies only to the checks performed. No mode starts
the daemon, requests inference, measures a job window or authorizes execution.
The fixed JSON fields omit model and GPU identifiers, ports, keys and raw
transport errors. The probe cannot certify a remote artifact or deployment.

### Check enrollment prerequisites

After verifying the release and private forwards, run
`python -B -m tools.check_blackwell_operator --enrollment-probe` from
the **operator's network namespace**. The runtime image includes the CLI in
`/app/tools` for an authorized operator shell. No HTTP endpoint runs it.
A successful probe on a workstation
only describes that workstation. The command uses the existing trust map
validator and requires at least one pinned public key scoped solely to
`blackwell-primary`. A shared or legacy key alone cannot pass. It checks
configuration, route and governance before any forward request.

The probe reads model inventory on both sides of a pair of authenticated
meter observations. It waits up to six seconds for a later sample with
a higher cumulative counter on the same GPU and counter epoch. A reset,
regression, conflicting same-time sample or observed setting change blocks
the check. Exit 2 includes a reason in the JSON report. Check the private
meter and its audience if the counter fails to advance. Avoid enabling
inference to force a new reading.

Exit 0 with `ENROLLMENT_PROBE_ONLY` describes these observations only.
Other GPU work can advance the counter. This command cannot enroll a node,
attest to loaded weights, prove signer possession, attribute energy to a
job or approve a start. Keep the independent signer and executor steps in
the [operator lifecycle](runbooks/governed-operator-lifecycle.md).

## Explicit activation

Set the following in the operator deployment only after the prerequisites pass.

| Variable | Required value |
| --- | --- |
| `A11OY_ENERGY_BLACKWELL_ONLY` | `1` for the private node alone. Absent or `0` selects normal behavior. Other values block dispatch. |
| `A11OY_BLACKWELL_FORWARD_PORT` | Dedicated local model forward |
| `A11OY_BLACKWELL_METER_FORWARD_PORT` | Separate local meter forward |
| `A11OY_BLACKWELL_MODEL_ID` | Single model alias, without a path |
| `A11OY_BLACKWELL_MODEL_SHA256` | Independently verified 64-character lowercase hex digest |
| `A11OY_BLACKWELL_GPU_UUID` | Exact NVML `GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx` identifier |

Ports must be distinct, between 1024 and 65535, excluding 11434. No port is
inferred. Use the authenticated operator control route
`POST /api/a11oy/v1/energy/operator/start`. Boot and watchdog starts are disabled
in this mode. A read-only probe checks the inventory and a signed meter GET at
`/` without generating tokens. A running worker waits at least 60 seconds
between sweeps. Use the corresponding `/stop` route before changing configuration.
Removing the opt-in restores the existing default pool and autostart policy on
restart, so keep it set while isolating a broken forward.

## Dispatch policy

A worker keeps its original mode, model ID, artifact digest, GPU UUID and both
forward ports. It rechecks these settings during startup, before dispatch,
during meter polling and before recording a job. An observed mismatch blocks
the next step and reports `access_configuration_error`. A request already sent
may still consume energy. The worker discards that window if it detects a
change before recording it. These checks cannot detect a change reverted
between reads or verify the artifact behind a forward. Stop the worker before
changing settings, verify the host and forwards, then recreate the worker and
repeat the operator check before explicit activation.

Both manual start and every inference require governance. The operator evaluates
the fixed prompt through the read-only governed turn with a RESTRICTED floor.
The gateway must select the configured model by its exact ID in the AIRGAP zone.
A reachable server that advertises a different model cannot satisfy that check.
Do not rename a model to match an eligible ID.

The turn must allow execution, pass both input guards, agree with the
constitution’s locked formulas and score bounds, and clear the Lambda tripwire.
The codename scan and the complete file-backed Colang policy must also pass.
Disabled governance, missing checks, a review decision or any denial blocks
the POST and reports `governance_denied`. The approval emits no receipt.
Only the separate post-completion turn can record a completed job’s governance.

## Evidence

A sweep sends a fixed READY prompt with a 64-token limit, checks the exact model,
assistant answer, stop reason and usage, and waits for a fresh counter poll.
Only a positive NVML delta on the same GPU and counter epoch bracketing the chat
emits a job. Each intermediate poll must keep the same GPU and epoch. Neither
time nor energy may go backwards, and a repeated timestamp must carry the same
counter. The worker discards a broken sequence even if a later reading would
have matched the original sample. A rejected or incomplete attempt may have consumed resources and
produces no verified window. Check `nodes_degraded`, `window_fresh` and
`window_measured_jobs` in operator status. Windows include other host work.
Per-job joules remain unavailable and nonbillable. A verified window alone
establishes no hardware ownership, signed composite receipt, restraint approval
or production readiness.

Public ledger job metadata is limited to the documented accounting fields. Private jobs display the public node and model labels. New charge decisions use the public node label so clients can hash the complete decision. If a historical decision commits private or unrecognized fields, the public receipt retains its original digest and reports `decision_withheld: true`. The individual receipt endpoint verifies the stored original. The internal ledger retains the original evidence.

The same rule applies to forensic reset receipts. The published v1 reset decision can include the generation and manifest digests, retained-file names, sizes and hashes, structured parse errors, and the prior chain verdict and retention anchor. Unknown nested fields or an unexpected structure withhold the decision; ordinary reset decisions remain independently hashable. Unsigned extensions are omitted from public ledger and receipt reads.

A public receipt lookup reports whether the stored decision re-hashed correctly and whether its decision bytes are available for independent public re-hashing. A historical model needs consistent public node identity to be displayed. An unreadable historical numeric contribution makes only its aggregate unavailable. Malformed receipt containers use the existing writer quarantine and verifiable reset path.
