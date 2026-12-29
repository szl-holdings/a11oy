#!/usr/bin/env python3
"""Host-side launcher for the A11oy private Blackwell meter systemd service."""
import argparse
import os
from pathlib import Path
import re
import sys
import time

# The unit uses isolated Python; only the reviewed release supplies application modules.
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "vendor")]
from szl_meter_access import MeterRequestVerifier


def read_config(directory):
    def read(name, limit):
        with (directory / name).open("rb") as source:
            raw = source.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("credential too large")
        return raw.decode("ascii").strip()

    audience = read("audience", 128)
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", audience)
    if not match or not 1024 <= int(match[1]) <= 65535 or int(match[1]) == 11434:
        raise ValueError("invalid private forward audience")
    gpu = read("gpu-uuid", 64)
    if not re.fullmatch(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", gpu):
        raise ValueError("invalid GPU identity")
    return gpu, MeterRequestVerifier(audience, read("client-keys.json", 8192))


def configured_exporter():
    # Configuration is read at exporter import. Preserve the approved private boundary.
    os.environ.update(OMEN_EXPORTER_BIND="127.0.0.1", OMEN_EXPORTER_PORT="9471",
                      OMEN_ENGINE_NAME="blackwell-primary", PEER_EXPORTERS="",
                      OMEN_SAMPLE_EVERY_S="2", OLLAMA_ENERGY_JSON="/dev/null")
    import omen_joule_exporter as exporter
    return exporter


def _counter_window_ready(exporter, gpu):
    """Require progress on the pinned GPU before startup, without priming the sampler."""
    previous = None
    for poll in range(2):
        if poll:
            time.sleep(exporter.SAMPLE_EVERY_S)
        rows, counters = exporter._read_gpu_sample(gpu)
        if len(rows) != 1 or len(counters) != 1:
            return False
        index, uuid, _, power = rows[0]
        counter = counters.get(index, {})
        stamp = counter.get("ts")
        energy = exporter._finite_nonnegative(counter.get("mj"))
        now = time.time()
        if (uuid != gpu or counter.get("uuid") != gpu or energy is None or
                exporter._finite_nonnegative(power) is None or
                not exporter._fresh_observation(stamp, now)):
            return False
        if previous is not None:
            old_index, old_stamp, old_energy = previous
            return (index == old_index and exporter._fresh_observation(old_stamp, now)
                    and stamp > old_stamp and energy > old_energy)
        previous = index, stamp, energy
    return False


def main(*, check=False):
    try:
        gpu, verifier = read_config(Path(os.environ["CREDENTIALS_DIRECTORY"]))
    except (KeyError, OSError, ValueError):
        print("Blackwell meter blocked: credentials or identity invalid.", file=sys.stderr)
        return os.EX_CONFIG

    exporter = configured_exporter()
    if not _counter_window_ready(exporter, gpu):
        print("Blackwell meter blocked: no fresh advancing counter on the pinned GPU.", file=sys.stderr)
        return os.EX_TEMPFAIL
    if check:
        print("Blackwell meter preflight passed. No listener started.")
        return 0
    return exporter.main(verifier=verifier, gpu_uuid=gpu)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check configuration and GPU without opening the port")
    raise SystemExit(main(check=parser.parse_args().check))
