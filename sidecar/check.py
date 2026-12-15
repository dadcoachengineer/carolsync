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
import os
import sys

import config as cfgmod


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validate a CarolSync config.yaml without starting the pipeline.")
    ap.add_argument("config", nargs="?", default=cfgmod.config_path(),
                    help="path to config.yaml (default: $CONFIG or /config/config.yaml)")
    ap.add_argument("--maps", help="face_maps.json to check against (default: faces.maps)")
    ap.add_argument("--no-maps", action="store_true", help="skip the face map checks")
    a = ap.parse_args(argv)

    notes, warnings, errors = [], [], []
    try:
        model, warnings = cfgmod.validate(cfgmod.read_yaml(a.config))
        if not a.no_maps:
            mp = a.maps or model.faces.maps
            if not a.maps and not os.path.exists(mp):
                local = os.path.join(os.path.dirname(os.path.abspath(a.config)), os.path.basename(mp))
                if os.path.exists(local):
                    notes.append(f"faces.maps: {mp} not found here; checked {local} instead")
                    mp = local
            e2, w2 = cfgmod.check_face_maps(model, cfgmod.read_maps(mp), mp)
            errors += e2
            warnings += w2
        if not (os.environ.get("ICECAST_SOURCE_PASSWORD") or model.republish.source_pass):
            warnings.append("republish.source_pass: not set here; the sidecar needs ICECAST_SOURCE_PASSWORD "
                            "from .env at runtime")
    except cfgmod.ConfigError as e:
        errors += e.errors
        warnings += e.warnings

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
