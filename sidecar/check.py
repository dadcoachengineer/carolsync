#!/usr/bin/env python3
"""
Validate config.yaml (and the face maps it points to) without starting the pipeline.

  python sidecar/check.py config/config.yaml              from the repo
  docker compose run --rm sidecar python check.py         inside the container (CONFIG is set)

Exit 0 when the config is usable (warnings allowed), 1 on errors.

faces.maps usually holds the container path (/config/face_maps.json). When that path does not
exist here, the file of the same name next to config.yaml is checked instead, which matches the
compose layout (./config is mounted at /config). --maps overrides; --no-maps skips the maps.
"""
import argparse
import sys

import config as cfgmod


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validate a CarolSync config.yaml without starting the pipeline.")
    ap.add_argument("config", nargs="?", default=cfgmod.config_path(),
                    help="path to config.yaml (default: $CONFIG or /config/config.yaml)")
    ap.add_argument("--maps", help="face_maps.json to check against (default: faces.maps)")
    ap.add_argument("--no-maps", action="store_true", help="skip the face map checks")
    a = ap.parse_args(argv)

    try:
        raw = cfgmod.read_yaml(a.config)
    except cfgmod.ConfigError as e:
        model, errors, warnings, notes = None, e.errors, e.warnings, []
    else:
        model, errors, warnings, notes = cfgmod.review(raw, a.config, maps=a.maps, check_maps=not a.no_maps)

    for m in notes:
        print(f"  note: {m}")
    for m in warnings:
        print(f"  warning: {m}")
    for m in errors:
        print(f"  error: {m}")
    plural = lambda n, w: f"{n} {w}" + ("" if n == 1 else "s")
    verdict = "FAILED" if errors else "OK"
    print(f"{a.config}: {verdict} ({plural(len(errors), 'error')}, {plural(len(warnings), 'warning')})")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
