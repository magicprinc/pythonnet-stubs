# pythonnet-stubs

[![CI](https://github.com/magicprinc/pythonnet-stubs/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/magicprinc/pythonnet-stubs/actions/workflows/ci.yml)
[![CodeQL](https://github.com/magicprinc/pythonnet-stubs/actions/workflows/codeql.yml/badge.svg?branch=master)](https://github.com/magicprinc/pythonnet-stubs/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/magicprinc/pythonnet-stubs/badge)](https://scorecard.dev/viewer/?uri=github.com/magicprinc/pythonnet-stubs)
[![PyPI](https://img.shields.io/pypi/v/pythonnet-stubs?style=flat&logo=pypi&logoColor=white)](https://pypi.org/project/pythonnet-stubs/)
[![Python versions](https://img.shields.io/pypi/pyversions/pythonnet-stubs?style=flat&logo=python&logoColor=white)](https://pypi.org/project/pythonnet-stubs/)
[![License: MIT](https://img.shields.io/github/license/magicprinc/pythonnet-stubs)](LICENSE)

`pythonnet-stubs` provides `stubgen`, a tool that generates type stubs (`.pyi`)
for .NET assemblies using Python.NET (`pythonnet`). It extracts assembly
metadata and compiler XML documentation into JSON files, then builds a
namespace-based stub package with Python docstrings.

## Project origin

`pythonnet-stubs` is a fork of the original `stubgen` project by Ryan Smith,
maintained by Andrej Fink. The original code is Copyright (c) 2021 Ryan Smith;
fork changes are Copyright (c) 2026 Andrej Fink. Both are distributed under the
MIT License.

## Requirements

- Python 3.13 or newer.
- `pythonnet>=3.0.0` and a .NET runtime it can load:
  - Windows: .NET Framework (`PYTHONNET_RUNTIME=netfx`, used by CI).
  - Linux: .NET runtime with CoreCLR (`PYTHONNET_RUNTIME=coreclr`, used by CI
    with .NET 8).
- `ruff` when formatting generated stubs with `build --format-files` or running
  the formatting tests. It is included in the `tests` extra.
- The assemblies to extract. If `<assembly>.xml` exists next to
  `<assembly>.dll`, compiler XML documentation is read as well.

## Installation

From PyPI:

```bash
python -m pip install pythonnet-stubs
```

Install from a checkout:

```bash
python -m pip install .
```

For tests and static checks:

```bash
python -m pip install ".[tests]"
```

From the repository root without installing, prefix commands with
`PYTHONPATH=src` (Windows PowerShell: `$env:PYTHONPATH = "src"`). The console
script `pythonnet-stubgen` and `python -m stubgen` invoke the same CLI.

## Command line

```text
usage: python -m stubgen [-h] [-v] [--verbose] [-o OUTPUT_DIR] [-t THREADS] command ...
```

Global options must come before the subcommand:

| Option | Description |
| --- | --- |
| `-v`, `--version` | Show the installed version (`0.0.0+source` without package metadata). |
| `--verbose` | Set log level to `DEBUG`. |
| `-o`, `--output-dir DIR` | Output directory, created if missing. Default: `.`. |
| `-t`, `--threads N` | Number of worker threads. Default: `1`. |

Use `pythonnet-stubgen --help` (or `python -m stubgen --help`),
`python -m stubgen extract --help` and `python -m stubgen build --help` for the
authoritative option lists.

### `extract`

```text
usage: python -m stubgen extract [-h] [-s] [-p PATHS] [-a | -b | -c] [assemblies ...]
```

Loads each assembly through Python.NET (`clr.AddReference`) and writes two files
per assembly into `-o/--output-dir`:

- `<AssemblyName>_<Version>_skeleton.json` — extracted types, members, and
  relationships.
- `<AssemblyName>_<Version>_doc.json` — the documentation tree for the
  assembly, populated from its compiler XML documentation when available.

Options:

| Option | Description |
| --- | --- |
| `assemblies` | Names of DLL assemblies to process. |
| `-s`, `--skip-failed` | Log failed assemblies and continue instead of aborting. |
| `-p`, `--path DIR` | Additional directory appended to `sys.path`; repeatable (`-p dir1 -p dir2`). |
| `-a`, `--all` | Process all predefined, built-in, and core assemblies. |
| `-b`, `--built_in` | Process built-in assemblies (`clr`, `clrmodule`, `mscorlib`). |
| `-c`, `--core` | Process core assemblies (`mscorlib`, `System`, `System.Core`). |

`-a`, `-b`, and `-c` are mutually exclusive. Existing output files are
overwritten.

#### XML documentation

The C# compiler can emit XML documentation next to the assembly (for example
`<GenerateDocumentationFile>true</GenerateDocumentationFile>` or `/doc`).
`extract` checks for a file with the same name as the assembly and a `.xml`
suffix (`MyLib.dll` → `MyLib.xml`). It reads member `summary`, `value`,
`remarks`, `param`, `returns`/`return`, and `exception` elements, simplifies
`see`/`seealso` references, and resolves `paramref`/`typeparamref` names.
Missing or unreadable XML logs a warning; the doc JSON is still written from the
skeleton with empty documentation.

`build` turns these docs into generated Python docstrings containing the
summary/remarks and `:param`, `:return:`, and `:except` fields, with quotes and
backslashes escaped.

### `build`

```text
usage: python -m stubgen build [-h] [-l LINE_LENGTH] [-f] skeletons docs
```

Merges the matching skeleton and doc JSON files and writes a stub tree under
`-o/--output-dir`. Each top-level namespace becomes `<Namespace>-stubs` and
nested namespaces become subpackages, with an `__init__.pyi` per namespace
(for example `System.Collections` → `System-stubs/Collections/__init__.pyi`).

| Option / argument | Description |
| --- | --- |
| `skeletons` | Relative glob pattern for skeleton JSON files. |
| `docs` | Relative glob pattern for doc JSON files. |
| `-l`, `--line-length N` | Maximum generated line/docstring length in characters. Default: `100`. |
| `-f`, `--format-files` | Run Ruff on generated `*.pyi` files under the output directory. Requires `ruff`. |

Both positional patterns are passed to `Path().glob()` relative to the current
working directory, not `-o/--output-dir`. Use relative patterns and quote them
so the shell does not expand them into multiple arguments. `-f` invokes Ruff in
isolated mode with `check --fix` and `format`, target Python 3.13, and the
configured line length.

## Examples

Run these from the repository root after installing the package (or with
`PYTHONPATH=src`).

Extract the bundled `TestLib` fixture, whose DLL and XML docs live in `test/`:

```bash
python -m stubgen -o output extract --path test TestLib
```

Extract with multiple threads, skip failing assemblies, and write JSON files to
`output/`:

```bash
python -m stubgen -t 4 -o output extract --skip-failed --path ./assemblies MyLibrary
```

Build stubs from the generated JSON files into `build/stubs`, formatting the
result:

```bash
python -m stubgen -o build/stubs build -f "output/*_skeleton.json" "output/*_doc.json"
```

Build from the checked-in sample JSON files:

```bash
python -m stubgen -o build/stubs build "src/stubs/*_skeleton.json" "src/stubs/*_doc.json"
```

## Tests and quality checks

The test suite includes Python.NET tests using `test/TestLib.dll` and
`test/TestLib.xml`. On Linux, install a .NET runtime and set
`PYTHONNET_RUNTIME=coreclr`; on Windows CI uses `netfx`.

```bash
python -m pip install ".[tests]"
python -m pytest -q
python -m pytest -q --cov=stubgen --cov-branch --cov-report=term-missing --cov-fail-under=90
python -m ruff check src/stubgen test
python -m ruff format --check src/stubgen test
python -m mypy
python -m bandit -q -c pyproject.toml -r src/stubgen
python -m compileall -q src/stubgen
```

`tox.ini` also defines coverage environments (`clean`, `py313`, `report`) with
Ruff available in the test environment.

CI installs the locked dependency set from `uv.lock` with
`uv sync --locked --extra tests`; direct `pip install ".[tests]"` remains
supported for local development.

GitHub Actions verifies the project on every push and pull request:

- `CI` (`ci.yml`): Ruff lint/format, mypy, and Bandit; tests on Windows and
  Ubuntu with Python 3.13 and 3.14, a 90% branch-coverage threshold, and
  dependencies installed from `uv.lock`; and a source distribution/wheel build
  check.
- `CodeQL` (`codeql.yml`): Python code scanning.
- `Scorecard supply-chain security` (`scorecard.yml`): OpenSSF Scorecard
  analysis.
- Dependabot checks GitHub Actions and Python dependency updates weekly.

All workflow actions are pinned to full commit SHAs.

## Releasing

Releases are published to PyPI from `vX.Y.Z` tags by
`.github/workflows/release.yml` using PyPI Trusted Publishing (OIDC, with no
API token stored in the repository). The workflow also attests the wheel and
sdist build provenance with GitHub artifact attestations (`actions/attest`),
publishes the resulting Sigstore bundle as
`pythonnet_stubs-X.Y.Z.sigstore.json`, and creates the GitHub Release with the
distributions, provenance bundle, and generated release notes. Configure a
pending publisher for project `pythonnet-stubs`, repository
`magicprinc/pythonnet-stubs`, workflow `release.yml`, and environment `pypi`
before pushing a release tag.

## License

MIT — see [LICENSE](LICENSE).
