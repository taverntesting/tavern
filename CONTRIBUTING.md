# Contributing

All configuration for the project should be put into `pyproject.toml`.

## Working locally

1. Create a virtualenv using whatever method you like (
   eg, [virtualenvwrapper](https://virtualenvwrapper.readthedocs.io/))

```shell
uv venv
```

1. Sync venv

```shell
uv sync --all-extras --all-packages --all-groups
```

## Running tests locally

To run a subset of the required tests, run the [smoke test script](/scripts/smoke.bash)

    ./scripts/smoke.bash

If on Windows, you should be able to just run the 'tox' commands in that file.

## Updating/adding a dependency

1. Add or update the dependency in [pyproject.toml](/pyproject.toml)

1. Update lock file

```shell
uv lock --upgrade
```

1. Sync venv

```shell
uv sync --all-extras --all-packages --all-groups
```

1. Run tests as above

## Pre-commit

Basic checks (formatting, import order) are done with pre-commit and are controlled
by [the yaml file](/.pre-commit-config.yaml).

After installing dependencies, Run

```bash
# check it works
pre-commit run --all-files
pre-commit install
```

Run every so often to update the pre-commit hooks

```bash
pre-commit autoupdate
```

### Fixing Python formatting issues

```bash
ruff format tavern/ tests/
ruff --fix tavern/ tests/
```

### Fix yaml formatting issues

```bash
pre-commit run --all-files
```

## Creating a new release

1. Bump the version, update the changelog and tag with
   `./scripts/bump.bash <new-version> --tag-message "<tag-message>"`, then push the commit and the
   tag as instructed (or pass `--push` to have the script do it)

1. Create a GitHub release for the tag with `gh release create <new-version> --notes-from-tag`.
   Publishing the release starts `.github/workflows/release.yml`, which builds the sdist and wheel

1. Approve the `pypi` deployment on the workflow run to upload to PyPI with attestations

## Building the documentation

After syncing the venv as above (which installs the `docs` dependency group):

```bash
uv run myst build --html
```

### Watching for changes

To automatically rebuild when files in the `docs/` folder change:

```bash
uv tool run watchfiles "uv run myst build --html" --filter all docs myst.yml
```
