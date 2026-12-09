"""The checkpoint command (docs/UPKEEP.md §6): one run that measures every
source again and builds a new pin and version, with no model calls.

    make checkpoint CUT=2027-08-01
    python3 -m checkpoint run --cut 2027-08-01

Every step writes into one new folder, `checkpoint-<cut>/`, under the
checkpoints folder (`CEOL_CHECKPOINTS`, or `checkpoints` in the private
`archive.toml`). Each step writes a `done` marker with its outputs' sha256s,
so a run that stops resumes from the last finished step. The steps are listed
in `steps.py`; nothing in this package publishes anything.
"""
