"""How word travels, in any world: big news reaches everyone at once, small news passes person to
person; whether a listener takes it in depends on who told them; in the retelling it can grow, by
accident or on purpose out of envy or a grudge; and the person talked about can speak up.

The setting decides where people talk and in what words a story grows (village aunties at the well,
or immortals by letter)."""

from __future__ import annotations

import json


def believes(w, listener: str, speaker: str, rng) -> bool:
    """People take in what friends tell them and doubt what people they dislike say."""
    t = w.trust(listener, speaker)
    if t >= 20:
        return True
    if t <= -20:
        return rng.random() < 0.15
    return rng.random() < 0.7


def distortion_chance(w, speaker, subject, mouthy: set[str], weights: dict | None = None) -> float:
    """How likely the teller is to make the story worse: a loose tongue, a grudge, or envy of the better off."""
    k = {"base": 0.03, "mouthy": 0.07, "grudge": 0.15, "envy": 0.1, **(weights or {})}
    chance = k["base"]
    if mouthy & set(json.loads(speaker["traits"])):
        chance += k["mouthy"]
    if subject is not None:
        if w.trust(speaker["id"], subject["id"]) <= -10:
            chance += k["grudge"]
        mine, theirs = w.account(speaker["household"])["money"], w.account(subject["household"])["money"]
        if theirs > max(2000, 3 * mine):
            chance += k["envy"]
    return min(chance, 0.5)


def distort(w, fact, speaker_id: str, rng, embellishments: list[str], source_event: int) -> str:
    """A worse version of a story, as a new false fact about the same person. Returns its id.
    A story grows once; a version that has already grown is passed on as it is."""
    if any(e in fact["text"] for e in embellishments):
        return fact["id"]
    extra = rng.choice(embellishments)
    text = fact["text"].rstrip("。") + extra
    existing = w.con.execute("SELECT id FROM facts WHERE text = ?", (text,)).fetchone()
    if existing:
        return existing["id"]
    return w.new_fact("rumor", text, subject=fact["subject"], harm_to=fact["harm_to"] or fact["subject"],
                      truth=0, spread=min(0.8, (fact["spread"] or 0.3) + 0.1), source_event=source_event)


def rebut(w, pid: str, fact_id: str, present: list[str]) -> int:
    """The person talked about speaks up: the story spreads less, and those who trust them stop believing it."""
    w.con.execute("UPDATE facts SET spread = round(spread * 0.4, 3) WHERE id = ?", (fact_id,))
    convinced = [q for q in present if q != pid and w.trust(q, pid) >= 20 and w.knows(q, fact_id)]
    for q in convinced:
        w.con.execute("DELETE FROM knowledge WHERE person = ? AND fact = ?", (q, fact_id))
    return len(convinced)
