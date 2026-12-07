"""The checkpoint command's entry point.

    python3 -m checkpoint run --cut 2027-08-01      a new checkpoint (steps 0 to 11)
    python3 -m checkpoint reproduce                 steps 4 to 10 on the pinned
                                                    versions' archived files
    python3 -m checkpoint archive-sync              copy what an archive root lacks
    python3 -m checkpoint archive-registry          archive the registry's pinned
                                                    files that no root holds yet
    python3 -m checkpoint status --cut 2027-08-01   which steps are done

Settings (each also an option): `CEOL_PRIVATE_REGISTRY` (the private
registry folder: withheld.toml, archive.toml, maintainer_accounts.toml),
`CEOL_CHECKPOINTS` (the folder that holds `checkpoint-<cut>/`; else
`checkpoints` in archive.toml), `CEOL_PREVIOUS_PIN` (the data folder of the
pin a checkpoint extends), `CEOL_PREVIOUS_HISTORY` (the previous
checkpoint's `private/listing_history.parquet`; absent, step 7 backfills),
`CEOL_EOL_REPO` (the OpenList checkout), and
`CEOL_PRIVATE` (the private folder the release build reads).
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from pathlib import Path

from . import archive as archive_mod
from . import registry as registry_mod
from .fetch import FetchError
from .history import HistoryError
from .resolve import ResolveError
from .screens import ScreenError
from .workspace import WorkspaceError
from .layout import Checkpoint, read_json
from .steps import (REPRODUCE, STEPS, Context, StepError, resume_plan,
                    resume_refusal, run_steps)

#: the folder name of a reproduction, in place of a cut date
REPRODUCE_NAME = "reproduce"


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    return _abs(value) if value else None


def _abs(value) -> Path:
    """A setting's path made absolute here: the steps run subprocesses in
    other working folders, where a relative path would point elsewhere."""
    return Path(value).expanduser().absolute()


def _context(args, mode: str, cut: dt.date) -> Context:
    private_dir = _abs(args.private_registry or registry_mod.PRIVATE_REGISTRY)
    reg = registry_mod.load(private_dir=private_dir)
    roots, configured = archive_mod.load_config(private_dir)
    root = _abs(args.root) if args.root else \
        (_env_path("CEOL_CHECKPOINTS") or configured)
    if root is None:
        raise StepError("no checkpoints folder: give --root, set "
                        "CEOL_CHECKPOINTS, or name `checkpoints` in archive.toml")
    root = _abs(root)
    ckpt = Checkpoint(root, cut)
    if mode == "reproduce":
        ckpt.dir = Path(root) / (getattr(args, "name", None) or REPRODUCE_NAME)
    ckpt.dir.mkdir(parents=True, exist_ok=True)
    from ceol.ingest.common import EOL_REPO
    previous = _abs(args.previous_pin) if args.previous_pin \
        else _env_path("CEOL_PREVIOUS_PIN")
    history = _abs(args.previous_history) \
        if getattr(args, "previous_history", None) \
        else _env_path("CEOL_PREVIOUS_HISTORY")
    if mode == "reproduce":
        history = None                    # a reproduction backfills, always
    private_src = _env_path("CEOL_PRIVATE") or registry_mod.REPO_ROOT / "private"
    http = None
    if mode == "run":
        from .fetch import Http
        http = Http()
    return Context(ckpt=ckpt, mode=mode, registry=reg,
                   previous_pin=previous, previous_history=history,
                   private_registry=private_dir, private_src=private_src,
                   eol_repo=_abs(EOL_REPO), roots=roots,
                   pending_dir=private_dir / "pending", http=http)


def _steps_arg(value: str | None, default: tuple[int, ...]) -> tuple[int, ...]:
    if not value:
        return default
    return tuple(int(v) for v in value.split(","))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m checkpoint")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("run", "reproduce", "status"):
        p = sub.add_parser(name)
        if name != "reproduce":
            p.add_argument("--cut", required=name == "run",
                           type=dt.date.fromisoformat)
        p.add_argument("--root", help="the folder that holds the checkpoint")
        p.add_argument("--private-registry")
        p.add_argument("--previous-pin")
        p.add_argument("--previous-history")
        if name != "run":
            p.add_argument("--name", help="a reproduction's folder name "
                           f"(default `{REPRODUCE_NAME}`)")
        p.add_argument("--from-step", type=int,
                       help="run this step and every later one again")
        p.add_argument("--to-step", type=int)
        p.add_argument("--steps", help="only these steps, comma-separated")
    for name in ("archive-sync", "archive-registry"):
        p = sub.add_parser(name)
        p.add_argument("--private-registry")
    args = ap.parse_args(argv)

    try:
        if args.command in ("archive-sync", "archive-registry"):
            private_dir = _abs(args.private_registry or
                               registry_mod.PRIVATE_REGISTRY)
            roots, _ = archive_mod.load_config(private_dir)
            if args.command == "archive-sync":
                report = archive_mod.sync(roots, private_dir / "pending")
            else:
                from .fetch import Http, archive_registry
                reg = registry_mod.load(private_dir=private_dir)
                report = archive_registry(reg, roots, private_dir / "pending",
                                          Http())
            # counts only: an archive path never goes to a terminal or a log
            for root, item in report.items():
                shown = {k: len(v) if isinstance(v, list) else v
                         for k, v in item.items()}
                print(f"{root}: {shown}")
            return 0
        if args.command == "status":
            mode = "reproduce" if args.cut is None else "run"
            ctx = _context(args, mode, args.cut or dt.date.today())
            numbers = _steps_arg(args.steps, REPRODUCE if mode == "reproduce"
                                 else tuple(n for n, _, _ in STEPS))
            # what the same command as `run` or `reproduce` would do
            refusal = resume_refusal(ctx, numbers, args.from_step)
            if refusal:
                print(f"a resume would stop: {refusal}")
            for number, name, state in resume_plan(ctx, numbers, args.from_step,
                                                   args.to_step):
                print(f"{number:2d} {name:12s} {state}")
            return 0
        if args.command == "reproduce":
            ctx = _context(args, "reproduce", dt.date(2026, 11, 14))
            numbers = _steps_arg(args.steps, REPRODUCE)
        else:
            ctx = _context(args, "run", args.cut)
            numbers = _steps_arg(args.steps, tuple(n for n, _, _ in STEPS))
        run_steps(ctx, numbers, from_step=args.from_step, to_step=args.to_step)
        if (ctx.ckpt.path("ASSERT.json")).exists() and args.command == "reproduce":
            result = read_json(ctx.ckpt.path("ASSERT.json"))
            print(f"[reproduce] {result.get('summary')}")
        return 0
    except (StepError, archive_mod.ArchiveError, registry_mod.RegistryError,
            FetchError, HistoryError, ResolveError, ScreenError,
            WorkspaceError) as e:
        print(f"[checkpoint] stopped: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        # any other error (an operating-system error names a file by its
        # path, a URL error quotes its URL, and either can be a withheld
        # source's): the full error is written to the private registry
        # folder, and the terminal gets its type only
        import traceback
        where = _abs(getattr(args, "private_registry", None) or
                     registry_mod.PRIVATE_REGISTRY) / "logs" / "last-error.txt"
        try:
            # the frames (code and line) and the error's type, never its
            # message, which is where a path or a URL would be
            where.parent.mkdir(parents=True, exist_ok=True)
            where.write_text("".join(traceback.format_tb(e.__traceback__))
                             + f"{type(e).__name__}"
                             + (f" (errno {e.errno})" if isinstance(e, OSError)
                                else "") + "\n", encoding="utf-8")
            note = "the full error is in the private registry's logs/last-error.txt"
        except OSError:
            note = "the full error could not be written down"
        print(f"[checkpoint] stopped: {type(e).__name__}; {note}",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
