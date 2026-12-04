# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Install a systemd unit for the Sirius runtime.

Zero-arg default writes ``/etc/systemd/system/sirius.service`` directly
(requires root: run with sudo). Use ``--print`` to preview instead.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections.abc import Sequence

SYSTEM_UNIT_PATH = "/etc/systemd/system/sirius.service"


def render_unit(
    *,
    user: str,
    workdir: str,
    python: str,
    env_file: str,
    log_file: str,
    description: str = "Sirius trading runtime",
) -> str:
    """Render the unit file text (no side effects, easy to test)."""
    for name, value in (
        ("user", user),
        ("workdir", workdir),
        ("python", python),
        ("env_file", env_file),
        ("log_file", log_file),
    ):
        if not value.strip():
            raise ValueError(f"{name} is required")
    return f"""[Unit]
Description={description}
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={user}
WorkingDirectory={workdir}
EnvironmentFile={env_file}
ExecStart={python} -m sirius run
Restart=always
RestartSec=10
StandardOutput=append:{log_file}
StandardError=append:{log_file}

[Install]
WantedBy=multi-user.target
"""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install a systemd unit for `sirius run` "
        "(defaults write /etc/systemd/system/sirius.service, needs root)"
    )
    parser.add_argument("--user", default=getpass.getuser())
    parser.add_argument("--dir", default=os.getcwd())
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--env-file", default="")
    parser.add_argument("--log-file", default="")
    parser.add_argument("--output", default="")
    parser.add_argument("--print", dest="preview", action="store_true")
    args = parser.parse_args(argv)
    workdir = os.path.abspath(args.dir)
    try:
        text = render_unit(
            user=args.user,
            workdir=workdir,
            python=args.python,
            env_file=args.env_file or os.path.join(workdir, ".env"),
            log_file=args.log_file or os.path.join(workdir, "logs", "sirius.log"),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    target = args.output or SYSTEM_UNIT_PATH
    if args.preview:
        print(text, end="")
        return 0
    try:
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(text)
    except PermissionError:
        print(
            f"cannot write {target}: permission denied (run with sudo)",
            file=sys.stderr,
        )
        return 1
    print(f"wrote {target}")
    print("next: systemctl daemon-reload && systemctl enable --now sirius")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
