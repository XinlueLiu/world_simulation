"""A hook for 世界意志 (the world's will): once a year a language model may look at the whole world and
choose one world-level event. What 世界意志 is, and which events it may choose, is Lue's to define
(see docs/迁移计划.md). Until then the menu in the config is empty and nothing happens; the hook only
shows where such decisions plug in, and how they would be checked and logged."""

from __future__ import annotations

import json

from . import cal
from .nature.decide import estimate_tokens, record_usage


def world_summary(w) -> str:
    year = cal.year_of(w.turn)
    lo = cal.abs_turn(year, 1)
    def n(sql, *a):
        return w.con.execute(sql, a).fetchone()[0]
    return (f"{cal.year_name(year)}年：有名有姓的活人{n('SELECT COUNT(*) FROM people WHERE alive = 1')}口；"
            f"今年挨饿{n('SELECT COUNT(*) FROM events WHERE kind = ? AND turn >= ?', 'hunger', lo)}户·旬，"
            f"死{n('SELECT COUNT(*) FROM events WHERE kind = ? AND turn >= ?', 'death', lo)}人，"
            f"生{n('SELECT COUNT(*) FROM events WHERE kind = ? AND turn >= ?', 'birth', lo)}人；"
            f"米价最高{n('SELECT MAX(price) FROM prices WHERE turn >= ?', lo)}文。")


def world_will(w, model) -> None:
    """Called at the end of each year. Does nothing unless the config lists allowed events and the model
    can answer a world-level question (method world_will(summary, menu) -> JSON text)."""
    if cal.tiy(w.turn) != cal.TURNS_PER_YEAR:
        return
    from . import trend
    if trend.stage(w) is not None:
        menu = [{"event": name, "what": trend.NAMES.get(name, name)} for name, _ in trend.pool(w)]
        if model is not None and hasattr(model, "world_will"):
            summary = world_summary(w) + f"山外的大势：{w.ws('stage_name')}。"
            reply = model.world_will(summary, menu)
            record_usage(w, calls=1, ai_decisions=1, code_decisions=0,
                         prompt_tokens=estimate_tokens(summary + json.dumps(menu, ensure_ascii=False)),
                         reply_tokens=estimate_tokens(reply), kind="world_will")
            try:
                picks = json.loads(reply)
                picks = picks if isinstance(picks, list) else [picks]
            except (TypeError, json.JSONDecodeError):
                picks = []
            allowed = {m["event"] for m in menu}
            for c in picks[:2]:
                if isinstance(c, dict) and c.get("event") in allowed:
                    trend.apply(w, c["event"], c.get("reason", ""))
        else:
            for name in trend.code_pick(w):  # no AI asked: a weighted draw by code
                trend.apply(w, name)
        return
    menu = w.cfg.get("world_will_menu") or []
    if not menu or model is None or not hasattr(model, "world_will"):
        return
    summary = world_summary(w)
    reply = model.world_will(summary, menu)
    record_usage(w, calls=1, ai_decisions=1, code_decisions=0, prompt_tokens=estimate_tokens(summary + json.dumps(menu,
                 ensure_ascii=False)), reply_tokens=estimate_tokens(reply), kind="world_will")
    try:
        choice = json.loads(reply)
    except (TypeError, json.JSONDecodeError):
        return
    if choice.get("event") not in {m["event"] for m in menu}:
        return
    w.event("world_will", f"世界意志：{choice.get('event')}（{choice.get('reason', '')}）", causes=[w.turn_event()],
            important=True, data=choice)
