"""The turn loop, and run / replay entry points."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import cal, life, load, minds, systems
from .db import connect, get_meta, history_digest, jdump, set_meta
from .models import Recorder, ReplayModel, make_model
from .state import World


def step(w: World, model=None) -> None:
    """Advance the world by one turn (one xun)."""
    t = w.turn + 1
    systems.start_turn(w, t)
    systems.aging(w)
    life.coming_of_age(w)
    systems.weather(w)
    systems.harvest(w)
    systems.set_price(w)
    systems.income(w)
    life.illness(w)
    life.marriage_season(w)
    life.births(w)
    acted = minds.decide_all(w, model) if model is not None else set()
    market_ev = systems.market(w)
    systems.orphans(w)
    systems.eat(w, market_ev)
    systems.debts(w)
    systems.granary(w)
    life.deaths(w)
    life.split_households(w)
    life.village_year(w)
    life.customs(w)
    life.outsiders(w)
    life.immortal_sighting(w)
    systems.return_home(w, acted)
    systems.gossip(w)
    systems.fade_rumors(w)
    systems.snapshot(w)
    systems.check_invariants(w)
    w.con.commit()


def run(world_dir, out_dir, *, seed: int, years: int | None = None, model_kind: str = "fake",
        replies_from: str | None = None, quiet: bool = False, on_build=None) -> dict:
    """Build the world from its files and run it. model_kind: none, fake, replay, openai, anthropic."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    w = load.build(world_dir, out / "world.db", seed)
    if on_build:
        on_build(w)
    years = years or w.cfg["years"]
    turns = years * cal.TURNS_PER_YEAR
    model = None
    if model_kind != "none":
        if model_kind == "replay":
            model = ReplayModel(replies_from)
            copy = out / "replies.jsonl"
            if Path(replies_from).resolve() != copy.resolve():
                copy.write_text(Path(replies_from).read_text(encoding="utf-8"), encoding="utf-8")
        else:
            model = Recorder(make_model(model_kind, seed, run_dir=out), out / "replies.jsonl")
    set_meta(w.con, "model", model_kind)
    started = time.time()
    for _ in range(turns):
        try:
            step(w, model)
        except Exception:
            w.con.close()
            raise
        if not quiet and w.turn % cal.TURNS_PER_YEAR == 0:
            print(f"  {cal.year_name(cal.year_of(w.turn))}跑完（第{w.turn}回合），用时{time.time() - started:.1f}秒",
                  flush=True)
    return _finish(w, out, seed=seed, years=years, model_kind=model_kind, elapsed=time.time() - started)


def _finish(w: World, out: Path, *, seed: int, years: int, model_kind: str, elapsed: float) -> dict:
    digest = history_digest(w.con)
    summary = run_summary(w)
    info = {"seed": seed, "years": years, "turns": years * cal.TURNS_PER_YEAR, "model": model_kind,
            "seconds": round(elapsed, 2), "digest": digest, **summary}
    (out / "run.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    w.con.close()
    pending = out / "pending.json"
    if pending.exists():
        pending.unlink()
    return info


def source_hash(world_dir) -> str:
    """Fingerprint of the world files and the engine code: a saved run can only be continued by the same."""
    h = hashlib.sha256()
    for path in sorted(Path(world_dir).glob("*.json")) + sorted(Path(__file__).parent.glob("*.py")):
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return h.hexdigest()


def advance(world_dir, run_dir, *, seed: int, years: int, fresh: bool = False) -> dict:
    """Run a file-model simulation as far as the saved answers go, stopping at the first turn that
    still needs answers. It continues from the saved database when the seed, the world files and the
    code are unchanged (every turn's randomness comes from the seed and the turn, and all state is in
    the database, so continuing gives the same history); otherwise, or with fresh, it replays from the
    start. Use `replay` at the end to check the whole history from scratch."""
    from .models import NeedAnswers
    out = Path(run_dir)
    db = out / "world.db"
    stamp = f"{seed}:{years}:{source_hash(world_dir)}"
    if not fresh and db.exists():
        con = connect(db)
        ok = get_meta(con, "advance_stamp", "") == stamp
        con.close()
        if ok:
            return _continue(out, seed=seed, years=years)
    try:
        info = run(world_dir, run_dir, seed=seed, years=years, model_kind="file", quiet=True,
                   on_build=lambda w: set_meta(w.con, "advance_stamp", stamp))
        return {"status": "done", **info}
    except NeedAnswers as e:
        return {"status": "waiting", "turn": e.turn, "pending": str(e.path)}


def _continue(out: Path, *, seed: int, years: int) -> dict:
    from .models import FileModel, NeedAnswers
    w = open_world(out)
    turns = years * cal.TURNS_PER_YEAR
    replies = out / "replies.jsonl"
    keep = [line for line in replies.read_text(encoding="utf-8").splitlines()
            if line and json.loads(line)["turn"] <= w.turn] if replies.exists() else []
    replies.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
    model = Recorder(FileModel(out), replies, append=True)
    started = time.time()
    while w.turn < turns:
        try:
            step(w, model)
        except NeedAnswers as e:
            w.con.rollback()  # the half-done turn is dropped; the database stays at the last full turn
            w.con.close()
            return {"status": "waiting", "turn": e.turn, "pending": str(e.path)}
        except Exception:
            w.con.rollback()
            w.con.close()
            raise
    return {"status": "done", **_finish(w, out, seed=seed, years=years, model_kind="file",
                                         elapsed=time.time() - started)}


def run_summary(w: World) -> dict:
    c = w.con
    def n(sql, *a):
        return c.execute(sql, a).fetchone()[0]
    return {
        "events": n("SELECT COUNT(*) FROM events"),
        "important_events": n("SELECT COUNT(*) FROM events WHERE important = 1"),
        "decisions": n("SELECT COUNT(*) FROM decisions"),
        "accepted": n("SELECT COUNT(*) FROM decisions WHERE status = 'accepted'"),
        "rejected": n("SELECT COUNT(*) FROM decisions WHERE status = 'rejected'"),
        "births": n("SELECT COUNT(*) FROM events WHERE kind = 'birth'"),
        "deaths": n("SELECT COUNT(*) FROM events WHERE kind = 'death'"),
        "marriages": n("SELECT COUNT(*) FROM events WHERE kind = 'marriage'"),
        "outsiders": n("SELECT COUNT(*) FROM events WHERE kind = 'outsider'"),
        "immortal_sightings": n("SELECT COUNT(*) FROM events WHERE kind = 'immortal'"),
        "living_named": n("SELECT COUNT(*) FROM people WHERE alive = 1"),
        "ever_named": n("SELECT COUNT(*) FROM people"),
        "village_size": c.execute("SELECT size FROM accounts WHERE id = 'g_village'").fetchone()[0],
    }


def open_world(out_dir) -> World:
    out = Path(out_dir)
    con = connect(out / "world.db")
    cfg = json.loads(con.execute("SELECT value FROM meta WHERE key = 'config'").fetchone()[0]) \
        if con.execute("SELECT 1 FROM meta WHERE key = 'config'").fetchone() else None
    if cfg is None:
        raise RuntimeError("database has no stored config")
    load.apply_calendar(cfg)
    return World(con, cfg)
