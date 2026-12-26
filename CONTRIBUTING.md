# Contributing

Bug reports, ideas and pull requests are welcome.

```console
git clone https://github.com/marufyunus/restorewright
cd restorewright
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

A few ground rules:

- Add a test for every behaviour you change.
- Never commit real hostnames, addresses, tokens or captures from a live site.
  Use the documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `2001:db8::/32`).
- Submit only work you have the right to license under Apache 2.0.
