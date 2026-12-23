"""Check Starlark scripts without running them, for use by editors.

Run it with ``python -m tavern.check_starlark``. It reads a JSON list of scripts from stdin:

    [{"key": "if", "script": "{var_x} > 2"}]

and writes a JSON list to stdout, with a list of problems for each script. See
``tavern._core.starlark.check`` for the format of a problem. If Starlark is not installed it
writes a message to stderr and exits with 1.
"""

import dataclasses
import json
import sys

from tavern._core import exceptions
from tavern._core.starlark.check import check_script


def main() -> int:
    # Read bytes, because the default encoding of stdin is not always UTF-8
    scripts = json.load(sys.stdin.buffer)

    try:
        results = [
            [dataclasses.asdict(p) for p in check_script(s["key"], s["script"])]
            for s in scripts
        ]
    except exceptions.DependencyMissingError as e:
        sys.stderr.write(f"{e}\n")
        return 1

    json.dump(results, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
