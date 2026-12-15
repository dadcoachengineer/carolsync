# Contributing

Issues and pull requests are welcome.

- Run `python -m pytest -q tests` before opening a PR; CI runs the same suite plus a secrets scan.
- Don't commit layout files, face maps of commercial props, recordings, or lyrics. Use
  `examples/demo_layout.xml` or a synthetic fixture in tests.
- Keep FPP interaction to the overlay API; CarolSync must never change a player's configuration.
