# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `film_join` job kind (Film plan A4): ONE join of a film's cut —
#          the snapshot of its locked clips the person asked to join — into a
#          new Made clip (media/studio_film_join.make: ffmpeg on the CPU, no GPU,
#          no Make). Its unit re-enters the isolation it was started in
#          (jobs/work: ISO_ARG), so the clip lands in that scope's store only.
#          Progress counts clips made alike through the one ambient sink
#          (jobs/progress); the last clip done = the parts are being put together. The result carries ids and
#          numbers only — the job's files live outside any isolation.
# index: validate | run
# AGENT_HEADER_END -->
"""Film join job.

args::

    {"film_id": "<film id>", "key": "<cut key>", "label": "Join film",
     "shots": [{"shot": "<shot id>", "n": 1, "take": "<take id>", "asset": "<clip id>"}]}

Exit: 0 when the film was joined; 3 when the film or a clip is gone, or a
clip cannot be read (the result says which shots).
"""

from __future__ import annotations


def validate(args: dict) -> None:
    from okuro.media.studio_film_join import ARG

    if not isinstance(args.get(ARG), str) or not args[ARG]:
        raise ValueError(f"film_join needs args.{ARG}: a film id")
    if not isinstance(args.get("key"), str) or not args["key"]:
        raise ValueError("film_join needs args.key: the cut's key")
    shots = args.get("shots")
    if not isinstance(shots, list) or not shots:
        raise ValueError("film_join needs args.shots: the locked clips in order")
    for s in shots:
        if not isinstance(s, dict) or not all(isinstance(s.get(k), str) and s[k]
                                              for k in ("shot", "take", "asset")):
            raise ValueError("each of args.shots is {shot, n, take, asset}")
        if isinstance(s.get("n"), bool) or not isinstance(s.get("n"), int) or s["n"] < 1:
            raise ValueError("each of args.shots has its shot number n (1, 2, …)")


def run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    """Inside the unit. ``(exit code, result)``."""
    from okuro.jobs import progress
    from okuro.jobs.kinds import EXIT_REFUSED
    from okuro.media import studio_film_join as FJ

    clips = len(args["shots"])
    progress.claim(FJ.UNIT, clips)

    def step(done: int, _total: int) -> None:
        progress.at(FJ.UNIT, min(done, clips))      # the join itself counts no clip

    try:
        got = FJ.make(args[FJ.ARG], args["shots"], args["key"], on_step=step)
    except FJ.JoinRefused as exc:
        return EXIT_REFUSED, {FJ.ARG: args[FJ.ARG], "error": exc.says, "shots": exc.shots,
                              "summary": f"film_join refused: {exc.says}",
                              "error_class": "permanent", "error_cause": exc.code,
                              "error_reason": exc.says}
    return 0, {**got, "summary": f"joined {got['shots']} shot(s) into version {got['version']}"}


__all__ = ["run", "validate"]
