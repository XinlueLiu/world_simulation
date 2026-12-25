"""The valley's land (docs/云岫村环境设定.md): fertility that thins with cropping and comes back with
manure or fallow, the stream's water as the ceiling on paddy, and land still to be reclaimed on the
south slope and, once the clan builds a dike, on the river flats. All numbers are placeholders."""

from __future__ import annotations

from . import cal
from .state import World

OTHER_PADDY = 450                       # the other villagers' paddy, not modelled field by field
WATER = {0: 450, 1: 520, 2: 600, 3: 600, 4: 600}   # paddy the stream can water, by rain level
SOUTH_SLOPE, FLATS = 150, 60            # mu that can be reclaimed
RAMP = [0.3, 0.5, 0.7, 0.85]            # share of a full crop in a new field's first years
HIRE_PER_MU = 800                       # 文 to have one mu reclaimed by hired hands
DIKE_COST = 5000


def configure(t: dict) -> None:
    """Take the land numbers from the world's tunables.json; the defaults above stand where it says nothing."""
    global OTHER_PADDY, WATER, SOUTH_SLOPE, FLATS, RAMP, HIRE_PER_MU, DIKE_COST
    OTHER_PADDY = t.get("other_paddy", 450)
    WATER = {int(k): v for k, v in t.get("water_by_rain", {"0": 450, "1": 520, "2": 600, "3": 600, "4": 600}).items()}
    SOUTH_SLOPE, FLATS = t.get("south_slope", 150), t.get("flats", 60)
    RAMP = list(t.get("young_field_ramp", [0.3, 0.5, 0.7, 0.85]))
    HIRE_PER_MU, DIKE_COST = t.get("hire_per_mu", 800), t.get("dike_cost", 5000)


def init(w: World) -> None:
    w.set_ws("south_slope_left", SOUTH_SLOPE)
    w.set_ws("flats_left", 0)            # the flats open once the dike is built
    w.set_ws("dike", False)
    for acc in w.con.execute("SELECT id, money FROM accounts WHERE kind = 'household'").fetchall():
        w.con.execute("UPDATE accounts SET fertility = ? WHERE id = ?", (60 if acc["money"] > 10000 else 50, acc["id"]))


def fert_factor(fertility: float) -> float:
    """Fertility 50 is ordinary; 100 gives four tenths more, 20 a quarter less."""
    return 0.6 + 0.8 * fertility / 100


def young_share(w: World, acc) -> float:
    if acc["young_mu"] <= 0:
        return 0.0
    years = (w.turn - acc["young_turn"]) // cal.TURNS_PER_YEAR
    return RAMP[min(years, len(RAMP) - 1)]


def water_factor(w: World, rain: int) -> float:
    """When there is more paddy than the stream can water, everyone's rice suffers alike."""
    paddy = OTHER_PADDY + sum(r[0] + r[1] for r in w.con.execute(
        "SELECT rice_mu, young_mu FROM accounts WHERE kind = 'household' AND closed = 0"))
    return min(1.0, WATER.get(rain, 600) / paddy) if paddy else 1.0


def mature(w: World) -> None:
    """New fields count as full paddy after five years."""
    for acc in w.con.execute("SELECT * FROM accounts WHERE young_mu > 0").fetchall():
        if w.turn - acc["young_turn"] >= 5 * cal.TURNS_PER_YEAR:
            w.con.execute("UPDATE accounts SET rice_mu = rice_mu + young_mu, young_mu = 0 WHERE id = ?", (acc["id"],))


def year_end(w: World) -> None:
    """Each 腊月: cropping thins the soil; manure brings it back for households that can keep animals;
    thin land is left fallow for a season."""
    if cal.tiy(w.turn) != cal.TURNS_PER_YEAR - 1:
        return
    mature(w)
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND"
                             " (rice_mu + wheat_mu + young_mu) > 0").fetchall():
        f = acc["fertility"] - 5
        if acc["money"] > 3000 or any("屠户" in m["job"] for m in w.members(acc["id"])):
            f += 7       # a pig or an ox, and the manure that comes with it
        elif acc["money"] > 800:
            f += 3       # ashes and night soil
        if f < 25:
            f += 15      # left fallow for a season
            w.set_ws(f"fallow:{acc['id']}", w.turn + cal.TURNS_PER_YEAR // 2)
        w.con.execute("UPDATE accounts SET fertility = ? WHERE id = ?", (max(15, min(100, f)), acc["id"]))


def fallow(w: World, aid: str) -> bool:
    return (w.ws(f"fallow:{aid}", 0) or 0) >= w.turn


def reclaim_season(w: World) -> bool:
    return cal.tiy(w.turn) in (31, 32, 33, 34, 35, 36, 1, 2, 3)


def land_left(w: World) -> float:
    return w.ws("south_slope_left", 0) + w.ws("flats_left", 0)


def reclaim(w: World, aid: str, mu: float) -> str:
    """Take mu of new land: from the south slope first, then the flats. Returns where it came from."""
    south = w.ws("south_slope_left", 0)
    take = min(mu, south)
    w.set_ws("south_slope_left", round(south - take, 1))
    where = "南坡"
    if take < mu:
        flats = w.ws("flats_left", 0)
        rest = min(mu - take, flats)
        w.set_ws("flats_left", round(flats - rest, 1))
        where = "南坡和河滩" if take else "河滩"
    acc = w.account(aid)
    # Several plots opened in different years are kept as one. Under architecture 2 its age is the plots'
    # average weighted by mu, so the older plot is not set back by a newer one; before, the newer one's.
    turn = w.turn
    if w.cfg.get("architecture", 1) >= 2 and acc["young_mu"] > 0:
        turn = round((acc["young_mu"] * acc["young_turn"] + mu * w.turn) / (acc["young_mu"] + mu))
    w.con.execute("UPDATE accounts SET young_mu = young_mu + ?, young_turn = ? WHERE id = ?", (mu, turn, aid))
    return where


def dike(w: World) -> None:
    """When the south slope is nearly taken, the clan builds a dike so the river flats can be farmed."""
    if w.ws("dike") or w.ws("south_slope_left", 0) > 30 or cal.tiy(w.turn) != 32:
        return
    yc = w.account("h_yicang")
    if yc["money"] < DIKE_COST:
        return
    w.transfer("h_yicang", "g_village", money=DIKE_COST)
    w.set_ws("dike", True)
    w.set_ws("flats_left", FLATS)
    w.event("dike", f"祠堂出钱{cal.cn_num(DIKE_COST)}文，召集全村在河滩筑堤，堤成以后河滩上能开出{cal.cn_num(FLATS)}亩田。",
            causes=[w.turn_event()], place="citang", important=True)


def storm_damage(w: World) -> None:
    """A storm year can wash out young fields on the flats."""
    if w.weather()["rain"] != 4 or not w.ws("dike"):
        return
    rng = w.rng("flood", w.turn)
    if rng.random() > 0.15:
        return
    hit = []
    for acc in w.con.execute("SELECT * FROM accounts WHERE young_mu > 0 ORDER BY id").fetchall():
        lost = round(acc["young_mu"] * 0.3, 1)
        if lost > 0:
            w.con.execute("UPDATE accounts SET young_mu = young_mu - ? WHERE id = ?", (lost, acc["id"]))
            w.set_ws("flats_left", round(w.ws("flats_left", 0) + lost, 1))
            hit.append(f"{acc['name']}{lost}亩")
    if hit:
        w.event("flood", "暴雨冲垮了河滩上的新田：" + "、".join(hit) + "，只能等明年再垦。",
                causes=[w.turn_event(), w.weather()["event"]], important=True)
