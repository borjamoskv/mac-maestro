# Contributing to Mac Maestro

Use Python 3.11 or later. CI covers macOS on Python 3.11 with the minimum MCP SDK and Python 3.14 with the newest compatible 1.x SDK.

## Reproduce the isolated checks

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,macos]' build
python -m pip check
ruff check .
python -m mypy src/mac_maestro
python -m pytest -q -rs --tb=short
```

The normal suite uses doubles and a real MCP client over stdio. Do not start user apps or request desktop permissions for these checks. Install the macOS extra on a Mac to avoid skipping the simulated AX coverage.

CI checks the package with strict mypy settings. The development extra includes the JSON Schema type stubs. Five PyObjC modules expose native symbols dynamically without stubs. Only these imports are exempt from missing-type errors. Native tests exercise the macOS behavior separately.

## Check the distribution

Build from a clean checkout. Use a fresh virtual environment outside the source tree to exercise the installed console script.

```sh
python -m build
envdir="$(mktemp -d)"
python -m venv "$envdir/venv"
py="$envdir/venv/bin/python"
"$py" -m pip install dist/*.whl
"$py" -m pip check
"$py" -I tests/check_distribution.py dist
for example in examples/*.py; do "$py" -I "$example"; done
```

The archive check compares packaged Python, Swift and typing resources with the checkout and rejects backup files, source symlinks and unexpected paths. It runs both installed console scripts, checks the three exit codes of `mac-maestro-diff` and verifies the MCP tool catalog over stdio.

## Opt-in native checks

Only use these commands in a local macOS session with existing permissions and permission to launch a private test panel. Stop if the foreground application or window changes. Do not enable foreground input. Run the tests one at a time.

```sh
MAC_MAESTRO_NATIVE_TESTS=1 python -m pytest -q -x -rs tests/test_native_background.py tests/test_visual.py
MAC_MAESTRO_NATIVE_TESTS=1 python -I tests/benchmark_native.py
```

Run the benchmark from the environment containing the installed package and the macOS extra. It uses a fresh helper directory, one panel and the installed MCP executable. A blocked or skipped native check leaves native coverage unverified. Keep the PR in draft until both real paths pass.

The [paired benchmark](docs/BENCHMARK.md#paired-comparison) needs a second trusted installation with a distinct source fingerprint. Both servers must support verified clicks. It uses the same nonactivating panel with 96 extra labels and requires Accessibility access.

## Pull requests

Use Conventional Commits. Include a regression for each bug, a successful example for each new behavior and updated documentation for interface changes. Describe the affected versions, test results and outstanding limitations. Exclude private screenshots, source paths from other projects and raw UI traces.
