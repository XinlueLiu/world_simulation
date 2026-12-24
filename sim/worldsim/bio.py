"""A short life sketch for a person, drawn from the event log and their own past choices.

It is sent with every question the model is asked about that person, so the model sees what has happened
to them and what they chose before, and keeps them consistent. It is worked out from the database each
time, so it always follows the events.
"""
from __future__ import annotations

import json

from . import cal
from .state import World

MILESTONES = ("marriage", "birth", "death", "inherit", "settle", "want_met", "venture_start", "return", "reclaim",
              "repay", "extend", "press", "relief", "refugees_answer", "outside", "levy", "expose", "propose",
              "ask_help", "unrest", "bandits", "refugees_raid", "headman", "leave")


def when(w: World, turn: int) -> str:
    """The date, with the year when it was not this year."""
    return cal.label(turn, cal.year_of(turn) != cal.year_of(w.turn))


def tun(w: World) -> dict:
    t = {"max_lines": 6, "line_chars": 44, "decisions_kept": 2}
    t.update(w.cfg.get("tunables", {}).get("bio", {}))
    return t


def lines(w: World, pid: str) -> list[str]:
    t = tun(w)
    marks = ",".join("?" * len(MILESTONES))
    rows = w.con.execute(f"SELECT turn, kind, summary FROM events WHERE important = 1 AND actors LIKE ? "
                         f"AND kind IN ({marks}) ORDER BY id DESC LIMIT 40",
                         (f'%"{pid}"%', *MILESTONES)).fetchall()
    out, seen = [], set()
    for r in rows:
        key = (r["kind"], r["summary"][:10])
        if key in seen:
            continue
        seen.add(key)
        text = r["summary"].rstrip("。")
        out.append(f"{when(w, r['turn'])}，{text[:t['line_chars']]}")
        if len(out) >= t["max_lines"]:
            break
    out.reverse()
    mine = w.con.execute("SELECT turn, parsed FROM decisions WHERE person = ? AND status = 'accepted' "
                         "AND parsed NOT LIKE '%\"by\": \"code\"%' AND parsed NOT LIKE '%\"by\":\"code\"%' "
                         "ORDER BY id DESC LIMIT ?", (pid, t["decisions_kept"])).fetchall()
    for r in reversed(mine):
        d = json.loads(r["parsed"])
        out.append(f"{when(w, r['turn'])}你拿的主意：{d.get('action')}，因为{(d.get('reason') or '')[:t['line_chars']]}")
    return out


def text(w: World, pid: str) -> str:
    ls = lines(w, pid)
    return ("【小传】" + "；".join(ls) + "。") if ls else ""
