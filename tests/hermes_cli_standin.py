"""A stand-in for the hermes command, for the install.sh tests.

It runs, in this process, the functions that `hermes config get` and `hermes config set` dispatch to,
so config.yaml is written by Hermes's own config code exactly as the real command writes it. It skips
the command's boot: run against a scratch Hermes home, that boot prepares a full dependency environment
for the new data root, which a test suite should not do once per test. `hermes plugins enable` is
recorded (see below). Any other command is refused, so a test fails if install.sh starts running
something else.

Every call is appended to the file named by LAL_HERMES_LOG, one line per call.
"""

from __future__ import annotations

import os
import sys


def _log(argv: list[str]) -> None:
    path = os.environ.get("LAL_HERMES_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(" ".join(argv) + "\n")


def main(argv: list[str]) -> int:
    _log(argv)
    if argv[:2] == ["config", "get"] and len(argv) == 3:
        from hermes_cli.config import get_config_value

        get_config_value(argv[2])
        return 0
    if argv[:2] == ["config", "set"] and len(argv) == 4:
        from hermes_cli.config import set_config_value

        set_config_value(argv[2], argv[3])
        return 0
    if argv[:2] == ["plugins", "enable"]:
        rest = list(argv[2:])
        allow = None
        if "--no-allow-tool-override" in rest:
            rest.remove("--no-allow-tool-override")
            allow = False
        if len(rest) == 1:
            if not os.environ.get("LAL_HERMES_REAL_ENABLE"):
                # Enabling a non-bundled plugin goes through PM's admission, which prepares the isolated
                # runtime the first time a Hermes home enables one: about 700 MB per scratch home. The
                # call is recorded and its config change is left out. LAL_HERMES_REAL_ENABLE=1 runs it.
                print(f"Plugin {rest[0]} enable recorded by the test stand-in.")
                return 0
            from hermes_cli.plugins_cmd import cmd_enable

            cmd_enable(rest[0], allow_tool_override=allow)
            return 0
    print(f"hermes stand-in: install.sh ran a command this test does not expect: {' '.join(argv)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
