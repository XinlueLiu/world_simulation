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


def _motive(w, speaker, subject) -> str | None:
    """Why someone would tell a good story about another as a bad one: a grudge, or envy."""
    if w.trust(speaker["id"], subject["id"]) <= -10:
        return "grudge"
    mine, theirs = w.account(speaker["household"])["money"], w.account(subject["household"])["money"]
    if theirs > max(5000, 5 * mine) and w.trust(speaker["id"], subject["id"]) < 30:
        return "envy"
    return None


def retell(w, fact, speaker, subject, rng, gt: dict, mouthy: set[str], source_event: int) -> str:
    """How a story comes out of this teller's mouth. A bad story can grow worse at each telling (a loose
    tongue, a grudge, envy), up to a few times along the way. A good story turns bad only for a teller with
    a reason (a grudge or envy), and then in words that fit the reason; a loose tongue without one only makes
    it bigger. Nobody tells a story against themselves or their own household. Returns the fact id passed on."""
    if speaker["id"] == subject["id"] or speaker["household"] == subject["household"]:
        return fact["id"]
    lists = gt["retell"]
    topics = lists.get("topics") or {}
    # What kind of story it is decides which words can be added: a feast's for a wedding, hoarding's for a
    # story about someone's grain, and plain ones for the rest.
    topic = next((name for name, spec in topics.items()
                  if any(word in fact["text"] for word in spec.get("words", []))), "other")
    pools = {k: (topics.get(topic, {}).get(k) or lists[k]) for k in ("bad", "good", "grudge", "envy")}
    every = {e for k in ("bad", "good", "grudge", "envy") for e in lists[k]} | {
        e for spec in topics.values() for k in ("good", "grudge", "envy", "bad") for e in spec.get(k, [])}
    grown = sum(1 for e in every if e in fact["text"])
    if grown >= lists.get("max_grow", 2):
        return fact["id"]
    k = {"base": 0.01, "mouthy": 0.04, "grudge": 0.08, "envy": 0.04, **(gt.get("distortion") or {})}
    loose = bool(mouthy & set(json.loads(speaker["traits"])))
    motive = _motive(w, speaker, subject)
    chance = k["base"] + (k["mouthy"] if loose else 0) + (k[motive] if motive else 0)
    chance *= lists.get("regrow_factor", 0.5) ** grown  # a story already stretched is stretched again less often
    if rng.random() >= chance:
        return fact["id"]
    bad = fact["harm_to"] is not None
    if bad:
        pool, harm = pools["bad"], fact["harm_to"]
    elif motive:
        pool, harm = pools[motive], subject["id"]
    elif loose:
        pool, harm = pools["good"], None
    else:
        return fact["id"]
    text = fact["text"].rstrip("。") + rng.choice(pool)
    existing = w.con.execute("SELECT id FROM facts WHERE text = ?", (text,)).fetchone()
    if existing:
        return existing["id"]
    return w.new_fact("rumor", text, subject=fact["subject"], harm_to=harm, truth=0,
                      spread=min(0.8, (fact["spread"] or 0.3) + 0.1), source_event=source_event)


def rebut(w, pid: str, fact_id: str, present: list[str]) -> int:
    """The person talked about speaks up: the story spreads less, and those who trust them stop believing it."""
    w.con.execute("UPDATE facts SET spread = round(spread * 0.4, 3) WHERE id = ?", (fact_id,))
    convinced = [q for q in present if q != pid and w.trust(q, pid) >= 20 and w.knows(q, fact_id)]
    for q in convinced:
        w.con.execute("DELETE FROM knowledge WHERE person = ? AND fact = ?", (q, fact_id))
    return len(convinced)
