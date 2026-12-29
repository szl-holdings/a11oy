# Linux Blackwell host meter

This unit serves the existing HMAC-authenticated exporter on IPv4 loopback port
9471. It reads GPU power and NVML counters without loading a model. Before an
owner enables the unit, approve the exact source revision and pinned Python
wheel, GPU UUID, destination host and SSH host key, private-forward allocation,
client enrollment, and deployment window.

## Check both unit scopes before staging

On a Linux GPU host, use the owning account and its normal user bus. From a
reviewed checkout run `/usr/bin/python3 -ISB box-scripts/check_blackwell_meter_host.py`.
The command checks the system manager and **that account's user manager**.
A missing system unit alone says nothing about an existing user service.
Other accounts' user managers are outside this observation.

Exit 0 with `HOST_LISTENER_ONLY` means one enabled running unit owns the
single IPv4 loopback listener at port 9471. The listener returned HTTP 403
for an anonymous GET. The tool checks the owner before and after the GET
and compares the unit's PID, invocation ID and restart count. It never
reads the service credentials, starts a service or follows redirects.

Exit 2 means this observation is unavailable. A failed user-bus query,
an invisible process owner and two loaded units all block success.
Reconcile the existing deployment with its owner before installing or
changing a service. Neither exit code authorizes installation. Continue
to require independent release and GPU approval, an authenticated consumer
probe and two fresh counter observations. This host check cannot verify
the running binary, private forward, enrolled client or workload energy.

## Stage without touching an installed service

From the reviewed checkout, set REV to the approved full commit ID. Use an empty
directory owned by the operator. These commands export committed bytes and vendor
the hash-locked NVML binding. They write no system files and start no processes
other than the staging tools.

```sh
set -eu
test "$(git rev-parse --verify "$REV^{commit}")" = "$REV"
stage=$(mktemp -d)
git archive --format=tar "$REV" szl_meter_access.py \
  box-scripts/omen_joule_exporter.py box-scripts/run_blackwell_meter.py \
  box-scripts/szl-blackwell-meter.service box-scripts/requirements-blackwell-meter.txt \
  > "$stage/source.tar"
tar -xf "$stage/source.tar" -C "$stage"
rm "$stage/source.tar"
python3 -m pip install --disable-pip-version-check --no-compile --no-deps \
  --only-binary=:all: --require-hashes --target "$stage/vendor" \
  -r "$stage/box-scripts/requirements-blackwell-meter.txt"
systemd-analyze verify "$stage/box-scripts/szl-blackwell-meter.service"
```

A preapproved local wheelhouse can use `--no-index --find-links` with the same
requirement. On the target, use a root-owned, read-only release directory under
`/opt/szl/blackwell-meter` and point `current` at that revision. The packaged
interpreter entrypoint uses the host's `/usr/bin/python3` in isolated,
no-site-packages mode, the vendored binding, `nvidia-smi`, and the host driver.
The service's dynamic user needs read access to the NVIDIA devices. Coordinate
that with the host owner before activation.

## Operator-supplied inputs

The unit consumes systemd credentials from root-owned files under
`/etc/szl/blackwell-meter`. Keep this directory mode 0700 and its files 0600.
Provision values using the owner's existing secret mechanism. Keep values out of
the repository, command arguments and service environment.

| File | Value |
| --- | --- |
| `client-keys.json` | Existing exporter JSON map of per-client IDs to independent private keys, as specified in [METER_REQUEST_AUTH.md](METER_REQUEST_AUTH.md). |
| `audience` | Exact `http://127.0.0.1:<meter-forward-port>` origin seen by the consumer. Use its separately allocated unprivileged port, distinct from its model port. |
| `gpu-uuid` | The independently approved `GPU-…` UUID for this host. |

The consumer needs the corresponding exact-origin entry in its own protected
`SZL_METER_HMAC_TARGETS`. Establish the approved SSH loopback forward from
**the consumer's own network namespace** to the host's `127.0.0.1:9471`.
Preserve the consumer's Host header and keep both clocks synchronized. A private
chat operator also requires its separately approved model forward and digest.
Neither the unit nor its preflight opens either forward.

## Preflight, activation and recovery

An authorized owner can run the following preflight with read access to the
three credential files on the host. Set `CREDENTIALS_DIRECTORY` to the
root-owned `/etc/szl/blackwell-meter` directory for this direct check.
The normal systemd launch supplies its own private credential directory. The preflight checks
authentication configuration and takes two readings one sampling interval apart.
Both must match the approved GPU and index, with fresh power and NVML readings
and a strictly increasing timestamp and energy counter. A failed counter check returns
75. The preflight exits before binding a socket.

The service applies the same checks before it listens. These two readings are
discarded. The running exporter still needs its own two fresh observations.
A passing preflight establishes host counter availability only. It provides no
proof of client enrollment, route eligibility or energy attributable to a job.

```sh
/usr/bin/python3 -I -S -B /opt/szl/blackwell-meter/current/box-scripts/run_blackwell_meter.py --check
```

After owner approval, install the staged unit under `/etc/systemd/system`, run
`systemctl daemon-reload`, then `systemctl enable --now szl-blackwell-meter.service`.
Confirm the listener is `127.0.0.1:9471`. Expect anonymous GET to return 403.
From the approved consumer namespace, use its provisioned HMAC client at the
exact audience to read `/` twice across successive polls. Verify engine
`blackwell-primary`, the selected GPU UUID, a continuous counter epoch and fresh
NVML deltas. Every poll selects only the enrolled UUID. Its disappearance or
ambiguous identity clears the private meter sample. A returning or renumbered
device needs two new matching observations. Enabling a meter does not start an inference operator or establish
per-job energy.

Crashes and unavailable hardware retry after 15 seconds, capped at five starts
per five minutes. An invalid credential format returns configuration exit code
78 and stops automatic retry. A missing systemd credential can fail before
Python runs. Correct the owner-controlled input or GPU access and use
`systemctl reset-failed szl-blackwell-meter.service` followed by an approved
start. A restart begins a new counter epoch. Wait for fresh samples again.
To withdraw the service, use `systemctl disable --now szl-blackwell-meter.service`.
Review the old release and re-run its preflight before changing `current` for a
rollback. Keep keys, tunnel changes and model work outside release staging.
