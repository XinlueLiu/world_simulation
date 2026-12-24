"""Calendar: one turn is one xun (10 days); 36 turns make a 360-day year.

Turns are counted from 1 across the whole run; turn_in_year (1..36) drives the seasons."""

STEMS = "甲乙丙丁戊己庚辛壬癸"
BRANCHES = "子丑寅卯辰巳午未申酉戌亥"
FIRST_YEAR_INDEX = 42  # 丙午, overridden by config at load time
TURNS_PER_YEAR = 36

MONTHS = ["正月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "冬月", "腊月"]
XUN = ["上旬", "中旬", "下旬"]
DIGITS = "零一二三四五六七八九"


def year_of(turn: int) -> int:
    """1-based year of the run."""
    return (turn - 1) // TURNS_PER_YEAR + 1


def tiy(turn: int) -> int:
    """Turn within its year, 1..36."""
    return (turn - 1) % TURNS_PER_YEAR + 1


def abs_turn(year: int, turn_in_year: int) -> int:
    return (year - 1) * TURNS_PER_YEAR + turn_in_year


def month_of(turn: int) -> int:
    """1-based month of a turn."""
    return (tiy(turn) - 1) // 3 + 1


def xun_of(turn: int) -> int:
    return (tiy(turn) - 1) % 3


def year_name(year: int) -> str:
    i = (FIRST_YEAR_INDEX + year - 1) % 60
    return STEMS[i % 10] + BRANCHES[i % 12] + "年"


def label(turn: int, with_year: bool = True) -> str:
    if turn <= 0:
        return "开局之前"
    text = MONTHS[month_of(turn) - 1] + XUN[xun_of(turn)]
    return (year_name(year_of(turn)) + text) if with_year else text


def season(turn: int) -> str:
    m = month_of(turn)
    if m <= 3:
        return "spring"
    if m <= 6:
        return "summer"
    if m <= 9:
        return "autumn"
    return "winter"


def cn_num(n: float) -> str:
    """Chinese numerals for whole numbers up to 99,999,999 (used in the chronicle)."""
    n = int(round(n))
    if n < 0:
        return "负" + cn_num(-n)
    if n < 10:
        return DIGITS[n]
    if n >= 10000:
        high, low = divmod(n, 10000)
        out = cn_num(high) + "万"
        if low:
            out += ("零" if low < 1000 else "") + cn_num(low)
        return out
    units = [(1000, "千"), (100, "百"), (10, "十")]
    out = ""
    rest = n
    zero = False
    for value, name in units:
        d, rest = divmod(rest, value)
        if d:
            if zero:
                out += "零"
                zero = False
            if not (value == 10 and d == 1 and not out):
                out += DIGITS[d]
            out += name
        elif out:
            zero = True
    if rest:
        if zero:
            out += "零"
        out += DIGITS[rest]
    return out


def cn_dou(x: float) -> str:
    """Grain in 斗 and 升 (ten 升 to a 斗), so half a 斗 reads 五升 instead of rounding to 零."""
    sheng = int(round(float(x) * 10))
    dou, rest = divmod(sheng, 10)
    if dou and rest:
        return f"{cn_num(dou)}斗{cn_num(rest)}升"
    if dou:
        return f"{cn_num(dou)}斗"
    return f"{cn_num(rest)}升" if rest else "零斗"
