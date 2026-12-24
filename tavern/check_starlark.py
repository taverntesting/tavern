"""Check Starlark scripts without running them, for use by editors.

Run it with ``python -m tavern.check_starlark``. It reads a JSON list of scripts from stdin:

    [{"key": "if", "script": "{var_x} > 2"}]

and writes a JSON list to stdout, with a list of problems for each script. See
``tavern._core.starlark.check`` for the format of a problem. If Starlark is not installed it
raises ``DependencyMissingError``, so the command exits with 1.
"""

import dataclasses
import json
import sys

from tavern._core.starlark.check import check_script


def main() -> None:
    # Read bytes, because the default encoding of stdin is not always UTF-8
    scripts = json.load(sys.stdin.buffer)

    results = [
        [dataclasses.asdict(p) for p in check_script(s["key"], s["script"])]
        for s in scripts
    ]

    json.dump(results, sys.stdout)


if __name__ == "__main__":
    main()
