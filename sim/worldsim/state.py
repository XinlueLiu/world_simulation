"""World: thin helpers over the SQLite database. Every read and write goes to the DB."""

from __future__ import annotations

import heapq
import json
import math
import random
import sqlite3

from . import cal
from .db import get_meta, jdump


def floor1(x: float) -> float:
    """Round down to one decimal, so a rounded amount never exceeds what is there."""
    return math.floor(x * 10 + 1e-9) / 10


class InvariantError(RuntimeError):
    """Raised when the world would break one of its own rules."""


class World:
    def __init__(self, con: sqlite3.Connection, config: dict):
        self.con = con
        self.cfg = config
        self.seed = int(get_meta(con, "seed", "0"))
        self.phase = "其他"  # what the money and grain moved for, for each household's ledger

    # ---- randomness -------------------------------------------------------
    def rng(self, *parts) -> random.Random:
        """A random stream fixed by the run seed and a name, so results never depend on call order."""
        return random.Random(":".join(str(p) for p in (self.seed, *parts)))

    # ---- world-level state (land left to reclaim, the outside trend's dials) -
    def ws(self, key: str, default=None):
        row = self.con.execute("SELECT value FROM world_state WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_ws(self, key: str, value) -> None:
        self.con.execute("INSERT INTO world_state (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE"
                         " SET value = excluded.value", (key, json.dumps(value, ensure_ascii=False)))

    # ---- basic reads ------------------------------------------------------
    @property
    def turn(self) -> int:
        return int(get_meta(self.con, "turn", "0"))

    def person(self, pid: str) -> sqlite3.Row:
        row = self.con.execute("SELECT * FROM people WHERE id = ?", (pid,)).fetchone()
        if row is None:
            raise KeyError(pid)
        return row

    def people(self) -> list[sqlite3.Row]:
        """Living people, in id order."""
        return self.con.execute("SELECT * FROM people WHERE alive = 1 ORDER BY id").fetchall()

    def all_people(self) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM people ORDER BY id").fetchall()

    def is_person(self, pid) -> bool:
        """True for a living person."""
        return isinstance(pid, str) and self.con.execute(
            "SELECT 1 FROM people WHERE id = ? AND alive = 1", (pid,)).fetchone() is not None

    def name(self, pid: str) -> str:
        row = self.con.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()
        if row:
            return row["name"]
        row = self.con.execute("SELECT name FROM accounts WHERE id = ?", (pid,)).fetchone()
        if row:
            return row["name"]
        row = self.con.execute("SELECT name FROM places WHERE id = ?", (pid,)).fetchone()
        return row["name"] if row else pid

    def account(self, aid: str) -> sqlite3.Row:
        row = self.con.execute("SELECT * FROM accounts WHERE id = ?", (aid,)).fetchone()
        if row is None:
            raise KeyError(aid)
        return row

    def members(self, aid: str) -> list[sqlite3.Row]:
        return self.con.execute(
            "SELECT * FROM people WHERE household = ? AND alive = 1 ORDER BY id", (aid,)).fetchall()

    def controls(self, pid: str, aid: str) -> bool:
        acc = self.account(aid)
        if self.person(pid)["household"] == aid:
            return True
        return pid in json.loads(acc["controllers"])

    def is_child(self, person: sqlite3.Row) -> bool:
        return person["age"] < self.cfg["child_age"]

    def need(self, person: sqlite3.Row) -> float:
        return self.cfg["food_child"] if self.is_child(person) else self.cfg["food_adult"]

    def household_need(self, aid: str) -> float:
        """What the household eats per turn; members working outside the mountains eat there."""
        return sum(self.need(p) for p in self.members(aid) if p["away_until"] <= self.turn)

    def want(self, pid: str) -> dict:
        return json.loads(self.person(pid)["want"])

    def traits(self, pid: str) -> list[str]:
        return json.loads(self.person(pid)["traits"])

    def price(self, turn: int | None = None) -> int:
        turn = self.turn if turn is None else turn
        row = self.con.execute(
            "SELECT price FROM prices WHERE turn <= ? ORDER BY turn DESC LIMIT 1", (turn,)).fetchone()
        return row["price"] if row else self.cfg["base_price"]

    def price_event(self, turn: int | None = None) -> int | None:
        turn = self.turn if turn is None else turn
        row = self.con.execute(
            "SELECT event FROM prices WHERE turn <= ? ORDER BY turn DESC LIMIT 1", (turn,)).fetchone()
        return row["event"] if row else None

    def weather(self, turn: int | None = None) -> sqlite3.Row | None:
        turn = self.turn if turn is None else turn
        return self.con.execute("SELECT * FROM weather WHERE turn = ?", (turn,)).fetchone()

    # ---- money and food ---------------------------------------------------
    def transfer(self, src: str, dst: str, *, money: int = 0, food: float = 0.0) -> None:
        """Move money and/or food between accounts. Nothing is created or destroyed."""
        if money < 0 or food < 0:
            raise InvariantError(f"negative transfer {src}->{dst}: {money} {food}")
        money = int(money)
        food = round(float(food), 3)
        s = self.account(src)
        if s["money"] < money or s["food"] + 1e-9 < food:
            raise InvariantError(
                f"{src} cannot pay {money}文/{food}斗 (has {s['money']}文/{s['food']}斗)")
        self.con.execute("UPDATE accounts SET money = money - ?, food = round(food - ?, 3) WHERE id = ?",
                         (money, food, src))
        self.con.execute("UPDATE accounts SET money = money + ?, food = round(food + ?, 3) WHERE id = ?",
                         (money, food, dst))
        self.note_flow(src, -money, -food)
        self.note_flow(dst, money, food)

    def note_flow(self, aid: str, money: int, food: float, phase: str | None = None) -> None:
        if not money and not food:
            return
        self.con.execute("INSERT INTO flows (turn, account, phase, money, food) VALUES (?,?,?,?,?)"
                         " ON CONFLICT (turn, account, phase) DO UPDATE SET money = money + excluded.money,"
                         " food = round(food + excluded.food, 3)",
                         (self.turn, aid, phase or self.phase, int(money), round(float(food), 3)))

    def consume(self, aid: str, food: float) -> None:
        """Food that is eaten leaves the world; this is the only food sink."""
        food = round(float(food), 3)
        acc = self.account(aid)
        if acc["food"] + 1e-9 < food:
            raise InvariantError(f"{aid} cannot eat {food}斗 (has {acc['food']})")
        self.con.execute("UPDATE accounts SET food = round(max(food - ?, 0), 3) WHERE id = ?", (food, aid))
        self.note_flow(aid, 0, -food, "吃粮" if self.phase == "其他" else self.phase)

    # ---- relationships ----------------------------------------------------
    def trust(self, a: str, b: str) -> int:
        row = self.con.execute("SELECT trust FROM relationships WHERE a = ? AND b = ?", (a, b)).fetchone()
        return row["trust"] if row else 0

    def adjust_trust(self, a: str, b: str, delta: int, kind: str = "相识") -> None:
        if a == b:
            return
        row = self.con.execute("SELECT trust FROM relationships WHERE a = ? AND b = ?", (a, b)).fetchone()
        if row:
            t = max(-100, min(100, row["trust"] + delta))
            self.con.execute("UPDATE relationships SET trust = ? WHERE a = ? AND b = ?", (t, a, b))
        else:
            self.con.execute("INSERT INTO relationships (a, b, kind, trust) VALUES (?, ?, ?, ?)",
                             (a, b, kind, max(-100, min(100, delta))))

    def knows_person(self, a: str, b: str) -> bool:
        """Who you can name: people you have a tie with, public figures, and neighbours."""
        if a == b:
            return True
        if not self.is_person(b):
            return False
        if self.con.execute("SELECT 1 FROM relationships WHERE (a = ? AND b = ?) OR (a = ? AND b = ?)",
                            (a, b, b, a)).fetchone():
            return True
        pa, pb = self.person(a), self.person(b)
        if pb["public"] or pa["household"] == pb["household"]:
            return True
        if pa["home"] == pb["home"] or pa["work_place"] == pb["work_place"]:
            return True
        # A village this small knows everyone who lives in it by name; newcomers from outside take time.
        return pb["origin"] != "outsider" and pa["origin"] != "outsider"

    # ---- knowledge --------------------------------------------------------
    def knows(self, pid: str, fact: str) -> bool:
        return self.con.execute("SELECT 1 FROM knowledge WHERE person = ? AND fact = ?",
                                (pid, fact)).fetchone() is not None

    def known_facts(self, pid: str) -> list[sqlite3.Row]:
        return self.con.execute(
            "SELECT f.* FROM facts f JOIN knowledge k ON k.fact = f.id WHERE k.person = ? ORDER BY f.id",
            (pid,)).fetchall()

    def spreading_facts(self, pid: str, since: int) -> list[sqlite3.Row]:
        """Facts this person might still talk about: spreadable and not stale."""
        return self.con.execute(
            "SELECT f.* FROM facts f JOIN knowledge k ON k.fact = f.id WHERE k.person = ? AND f.spread > 0"
            " AND (f.created_turn >= ? OR f.kind = 'rumor') ORDER BY f.id", (pid, since)).fetchall()

    def fact(self, fid) -> sqlite3.Row | None:
        if not isinstance(fid, str):
            return None
        return self.con.execute("SELECT * FROM facts WHERE id = ?", (fid,)).fetchone()

    def learn(self, pid: str, fid: str, via_person: str | None, via_event: int | None) -> bool:
        if self.knows(pid, fid):
            return False
        self.con.execute("INSERT INTO knowledge (person, fact, turn, via_person, via_event) VALUES (?,?,?,?,?)",
                         (pid, fid, self.turn, via_person, via_event))
        return True

    def new_fact(self, kind: str, text: str, *, subject=None, harm_to=None, spread=0.3,
                 truth=1, source_event=None) -> str:
        n = self.con.execute("SELECT COUNT(*) FROM facts WHERE id LIKE 'E%'").fetchone()[0]
        fid = f"E{n + 1:03d}"
        self.con.execute(
            "INSERT INTO facts (id, kind, text, truth, subject, harm_to, spread, created_turn, source_event)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (fid, kind, text, truth, subject, harm_to, spread, self.turn, source_event))
        return fid

    # ---- places and movement ---------------------------------------------
    def edges(self) -> list[sqlite3.Row]:
        return self.con.execute("SELECT * FROM edges ORDER BY a, b").fetchall()

    def edge_open(self, edge: sqlite3.Row) -> bool:
        w = self.weather()
        if w is None:
            return True
        if edge["kind"] == "mountain":
            return bool(w["mountain_open"])
        if edge["kind"] == "pass":
            return bool(w["pass_open"])
        return True

    def path_days(self, src: str, dst: str) -> float | None:
        """Shortest open path in days, or None when no open path exists (Dijkstra)."""
        if src == dst:
            return 0.0
        graph: dict[str, list[tuple[str, float]]] = {}
        for e in self.edges():
            if not self.edge_open(e):
                continue
            graph.setdefault(e["a"], []).append((e["b"], e["days"]))
            graph.setdefault(e["b"], []).append((e["a"], e["days"]))
        best = {src: 0.0}
        heap = [(0.0, src)]
        while heap:
            d, node = heapq.heappop(heap)
            if node == dst:
                return d
            if d > best.get(node, 1e18):
                continue
            for nxt, w in sorted(graph.get(node, [])):
                nd = d + w
                if nd < best.get(nxt, 1e18):
                    best[nxt] = nd
                    heapq.heappush(heap, (nd, nxt))
        return None

    def can_reach(self, pid: str, place: str, limit: float | None = None) -> bool:
        limit = self.cfg["errand_days"] if limit is None else limit
        days = self.path_days(self.person(pid)["location"], place)
        return days is not None and days <= limit

    def present_at(self, place: str) -> list[str]:
        """People at a place this turn: where they are, plus their workplace when they are at home."""
        out = []
        for p in self.people():
            if p["away_until"] > self.turn:
                continue  # working or travelling outside the mountains
            if p["location"] == place:
                out.append(p["id"])
            elif p["location"] == p["home"] and p["work_place"] == place:
                out.append(p["id"])
        return out

    # ---- events -----------------------------------------------------------
    def event(self, kind: str, summary: str, *, causes: list, place: str | None = None,
              actors: list[str] | None = None, data: dict | None = None,
              decision: int | None = None, important: bool = False) -> int:
        """Log an event. Every event must name at least one cause (an event id or a decision)."""
        root_kinds = {"turn", "seed"}
        clean = sorted({int(c) for c in causes if c is not None})
        if not clean and decision is None and kind not in root_kinds:
            raise InvariantError(f"event without a cause: {kind} {summary}")
        data = dict(data or {})
        if actors:
            # Remember which household each actor belonged to at the time, for story lines.
            hh = {}
            for a in actors:
                row = self.con.execute("SELECT household FROM people WHERE id = ?", (a,)).fetchone()
                if row:
                    hh[a] = row["household"]
            data.setdefault("hh", hh)
        cur = self.con.execute(
            "INSERT INTO events (turn, kind, place, actors, summary, data, causes, decision, important)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (self.turn, kind, place, jdump(actors or []), summary, jdump(data),
             jdump(clean), decision, int(important)))
        return cur.lastrowid

    def turn_event(self) -> int:
        row = self.con.execute("SELECT id FROM events WHERE turn = ? AND kind = 'turn'",
                               (self.turn,)).fetchone()
        return row["id"]

    def label(self, turn: int | None = None) -> str:
        return cal.label(self.turn if turn is None else turn)
