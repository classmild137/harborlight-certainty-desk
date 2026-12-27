#!/usr/bin/env python3
"""Harborlight Certainty Desk - sandbox entrypoint (program/v1).

The live trading loop runs outside the sandbox against predicted.gg;
this entrypoint simply publishes the bot descriptor (PREDICTED.json)
into the output directory so the harness can inspect exactly which
agent, venue, and risk limits the entry declares. The copy is
byte-for-byte identical on every run and is swapped into place
atomically, so a reader never observes a half-written file.
"""

import os
import sys
import tempfile


def descriptor_source():
    """Locate PREDICTED.json: bot dir override first, else beside us."""
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR")
    if bot_dir:
        candidate = os.path.join(bot_dir, "PREDICTED.json")
        if os.path.isfile(candidate):
            return candidate
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "PREDICTED.json")


def output_directory():
    """Destination folder from the harness, defaulting to /output."""
    return os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"


def publish(source_path, dest_dir):
    """Copy source bytes into dest_dir atomically; return byte count."""
    with open(source_path, "rb") as handle:
        payload = handle.read()
    os.makedirs(dest_dir, exist_ok=True)
    final_path = os.path.join(dest_dir, "PREDICTED.json")
    fd, staging_path = tempfile.mkstemp(
        dir=dest_dir, prefix=".predicted-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as staging:
            staging.write(payload)
            staging.flush()
            os.fsync(staging.fileno())
        os.replace(staging_path, final_path)
        os.chmod(final_path, 0o644)
    except BaseException:
        try:
            os.unlink(staging_path)
        except OSError:
            pass
        raise
    return len(payload)


def main():
    source = descriptor_source()
    dest = output_directory()
    size = publish(source, dest)
    print(f"harborlight: PREDICTED.json published ({size} bytes) -> {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
