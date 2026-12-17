"""Deterministic grading for the eval set (no LLM judge).

A gold number only counts when it is a figure in the answer: dates, clock times, window phrases
("24 ชั่วโมง", "last 7 days") and fixed constants (PM2.5, PM10, N95, the 37.5 standard, µg/m3) are
removed first. When the gold row has a label (a province or station), the number must sit next to that
label or be the answer's main (first) figure. Province names match on word boundaries, not substrings.
"""

from __future__ import annotations

import re
from typing import Any

# ---------------------------------------------------------------- numbers

# "1,234.5" (thousands), "31,2" (decimal comma), "31.2", "-12". Not part of a word ("r1", "h2") or an
# identifier; a minus counts only at the start or after a space/bracket, so "30-40" is not 30 and -40.
NUM_RE = re.compile(
    r"(?<![A-Za-z\d.,_])(?:(?<=[\s(\[:=])-|^-)?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?)(?![A-Za-z\d_])"
)

_TH_MONTHS = (
    r"ม\.?\s?ค\.?|ก\.?\s?พ\.?|มี\.?\s?ค\.?|เม\.?\s?ย\.?|พ\.?\s?ค\.?|มิ\.?\s?ย\.?|ก\.?\s?ค\.?|ส\.?\s?ค\.?|"
    r"ก\.?\s?ย\.?|ต\.?\s?ค\.?|พ\.?\s?ย\.?|ธ\.?\s?ค\.?|มกราคม|กุมภาพันธ์|มีนาคม|เมษายน|พฤษภาคม|มิถุนายน|"
    r"กรกฎาคม|สิงหาคม|กันยายน|ตุลาคม|พฤศจิกายน|ธันวาคม"
)
# "May" is left out: "may 3" is more often the verb than the date.
_EN_MONTHS = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
              r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_UNIT = r"(?:µg|μg|ug|มคก)\.?\s*/\s*(?:m3|m³|ลบ\.?\s*ม\.?)|ไมโครกรัม(?:ต่อ|/)\s*ลูกบาศก์เมตร|micrograms?"

# Removed before numbers are read: they are never the answer's figure.
_NOISE = [
    r"\d{4}-\d{2}-\d{2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?",                 # ISO date / datetime
    r"\d{1,2}/\d{1,2}(?:/\d{2,4})?",                                       # 15/12, 15/12/69
    rf"(?:วันที่\s*)?\d{{1,2}}\s*(?:{_TH_MONTHS})(?:\s*(?:พ\.ศ\.|ค\.ศ\.)?\s*\d{{2,4}})?",  # 15 ธ.ค. 2569
    r"วันที่\s*\d{1,2}",                                                    # วันที่ 15
    rf"(?i:\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_EN_MONTHS})\b(?:,?\s*\d{{4}})?)",            # 15 Dec 2026
    rf"(?i:\b(?:{_EN_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s*\d{{4}})?)",          # Dec 15, 2026
    r"(?:พ\.ศ\.|ค\.ศ\.)\s*\d{4}",
    r"\d{1,2}:\d{2}(?::\d{2})?\s*(?:น\.|น|am|pm|AM|PM)?",                  # 07:00 น.
    r"\d{1,2}\.\d{2}\s*น\.",                                                # 07.00 น.
    r"\d{1,2}\s*(?:โมง(?:เช้า|เย็น)?|นาฬิกา)",                               # 7 โมง
    r"(?i:\b(?:last|past|latest|previous|next)\s+\d+\s*(?:days?|hours?|h)\b)",
    r"(?i:\b\d+-(?:hour|hr|day)\b|\b24\s*(?:hours?|hrs?|h)\b)",                 # 24-hour, 7-day, 24 hours
    r"\d+\s*(?:ชั่วโมง|ชม\.?|วัน)\s*(?:ล่าสุด|ที่ผ่านมา|ข้างหน้า|ก่อนหน้า)",    # 7 วันล่าสุด
    r"(?:ใน|ช่วง|เฉลี่ย|ราย)\s*\d+\s*(?:ชั่วโมง|ชม\.?)",                       # เฉลี่ย 24 ชั่วโมง
    r"(?i:\bPM\s?2[.,]5\b|\bPM\s?10\b|\bN\s?95\b|\bKN\s?95\b|\bFFP[123]\b|\bAQI\b)",
    _UNIT,
]
_NOISE_RE = re.compile("|".join(f"(?:{p})" for p in _NOISE))
STANDARD = 37.5


def _num(token: str) -> float:
    if re.fullmatch(r"-?\d+,\d{1,2}", token):  # decimal comma: "31,2"
        return float(token.replace(",", "."))
    return float(token.replace(",", ""))


def numbers_in(text: str) -> list[float]:
    """Every number in the text (dates and constants included)."""
    return [_num(m.group()) for m in NUM_RE.finditer(text)]


def _close(n: float, value: float) -> bool:
    return abs(n - value) <= max(0.15, abs(value) * 0.02)


def figures(text: str, gold: float | None = None) -> list[tuple[int, float]]:
    """(position, value) of the answer's figures, after removing dates, times and constants.
    The 37.5 standard is ignored unless it is the gold value itself."""
    clean = _NOISE_RE.sub(lambda m: " " * len(m.group()), text)  # keep positions
    out = []
    for m in NUM_RE.finditer(clean):
        v = _num(m.group())
        if v == STANDARD and not (gold is not None and _close(STANDARD, gold)):
            continue
        out.append((m.start(), v))
    return out


# ---------------------------------------------------------------- names

# Other spellings visitors and models use. English names come from the provinces table.
EXTRA_ALIASES = {
    "กรุงเทพฯ": ["กรุงเทพมหานคร", "กรุงเทพ", "กทม", "Bangkok", "BKK"],
    "พระนครศรีอยุธยา": ["อยุธยา", "Ayutthaya"],
    "อ่างทอง": ["Ang Thong"],
    "ชลบุรี": ["Chonburi", "Chon Buri"],
    "สุพรรณบุรี": ["Suphan Buri", "Suphanburi"],
    "ปัตตานี": ["Pattani"],
    "กาฬสินธ์ุ": ["กาฬสินธุ์", "Kalasin"],
}
# Common Thai words that contain a short province name (แพร่กระจาย, ตากแดด, น่านน้ำ, ไม่เลย).
_TH_COMPOUNDS = {
    "แพร่": ["แพร่กระจาย", "แพร่หลาย", "แพร่เชื้อ", "แพร่ระบาด", "แพร่ภาพ", "แพร่ข่าว", "เผยแพร่", "การแพร่"],
    "ตาก": ["ตากแดด", "ตากผ้า", "ตากลม", "ตากฝน", "ตากใบ"],
    "น่าน": ["น่านน้ำ", "น่านฟ้า"],
}
# Names that are also everyday words ("ดีเลย"): only "จังหวัดเลย" / "จ.เลย" count.
_TH_NEEDS_PREFIX = {"เลย"}
# A name that starts or ends mid-syllable is part of another word: a leading vowel (เ แ โ ใ ไ) just
# before it, or a following vowel / tone mark / ะ า ำ just after it.
_TH_LEAD = "\u0e40\u0e41\u0e42\u0e43\u0e44"
_TH_FOLLOW = "".join(map(chr, [0x0E30, 0x0E31, 0x0E32, 0x0E33, *range(0x0E34, 0x0E3B), 0x0E45, *range(0x0E47, 0x0E4E)]))


def _is_thai(s: str) -> bool:
    return any("\u0e00" <= ch <= "\u0e7f" for ch in s)


def _spans(name: str, text: str) -> list[tuple[int, int]]:
    """Where `name` occurs in `text` as a word of its own."""
    if not name:
        return []
    if not _is_thai(name):
        return [m.span() for m in re.finditer(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text, re.IGNORECASE)]
    out = []
    for m in re.finditer(re.escape(name), text):
        s, e = m.span()
        if s > 0 and text[s - 1] in _TH_LEAD:
            continue
        if e < len(text) and text[e] in _TH_FOLLOW:
            continue
        if name in _TH_NEEDS_PREFIX and not re.search(r"(?:จังหวัด|จ\.)\s*$", text[max(0, s - 10):s]):
            continue
        inside = False
        for word in _TH_COMPOUNDS.get(name, []):
            off = word.find(name)
            if text[max(0, s - off):s - off + len(word)] == word:
                inside = True
                break
        if not inside:
            out.append((s, e))
    return out


def names_for(value: str, aliases: dict[str, str]) -> list[str]:
    names = [value, *EXTRA_ALIASES.get(value, [])]
    if aliases.get(value):
        names.append(aliases[value])
    return names


def label_spans(value: str, text: str, aliases: dict[str, str]) -> list[tuple[int, int]]:
    return sorted(sp for n in names_for(value, aliases) for sp in _spans(n, text))


def name_present(value: str, text: str, aliases: dict[str, str]) -> bool:
    return bool(label_spans(value, text, aliases))


# ---------------------------------------------------------------- values

_HIGH = r"สูงสุด|สูงที่สุด|มากที่สุด|แย่ที่สุด|(?i:highest|most|worst|peak|top)"
_LOW = r"ต่ำสุด|ต่ำที่สุด|น้อยที่สุด|ดีที่สุด|(?i:lowest|least|best|cleanest)"
_RANK = r"อันดับ\s*1|อันดับแรก"
_HOUR_RE = re.compile(
    r"(?<![\d.:])(\d{1,2})(?::\d{2}|\.\d{2}\s*น|\s*(?:โมง|นาฬิกา|น\.)|\s*(?i:am|pm|h\b|o'clock))"
)
HOUR_COLUMNS = {"h", "hour", "hr"}


def _province_mentions(text: str, aliases: dict[str, str]) -> list[tuple[int, str]]:
    hits = []
    for th in set(aliases) | set(EXTRA_ALIASES):
        for s, _ in label_spans(th, text, aliases):
            hits.append((s, th))
    return sorted(hits)


def _superlatives(question: str) -> re.Pattern:
    """Superlatives in the direction the question asks (highest vs lowest)."""
    high, low = re.search(_HIGH, question), re.search(_LOW, question)
    words = [_RANK] + ([_HIGH] if high or not low else []) + ([_LOW] if low or not high else [])
    return re.compile("|".join(words))


def main_label_ok(value: str, text: str, aliases: dict[str, str], question: str = "") -> bool:
    """For a "which province is highest" answer: the gold province must be the one the answer names
    first, or the one right after (or just before) a superlative such as สูงสุด / highest."""
    mentions = _province_mentions(text, aliases)
    if not mentions:
        return name_present(value, text, aliases)
    if mentions[0][1] == value:
        return True
    for m in _superlatives(question).finditer(text):
        after = [p for p in mentions if p[0] >= m.end()]
        before = [p for p in mentions if p[0] < m.start() and m.start() - p[0] <= 40]
        if (after and after[0][1] == value and after[0][0] - m.end() <= 60) or (before and before[-1][1] == value):
            return True
    return False


def hour_present(value: int, text: str) -> bool:
    """The gold hour must be the hour named next to a peak word, or the first hour in the answer."""
    hours = [(m.start(), int(m.group(1))) for m in _HOUR_RE.finditer(text)]
    if not hours:
        return False
    peaks = list(re.finditer(_HIGH, text))
    if not peaks:
        return hours[0][1] == value
    for m in peaks:
        nxt = [h for h in hours if h[0] >= m.end() and h[0] - m.end() <= 60]
        if nxt and nxt[0][1] == value:
            return True
    return False


def number_present(value: float, text: str, near: list[tuple[int, int]] | None = None, window: int = 60) -> bool:
    """`value` is one of the answer's figures. When the gold row has a label (`near` is a list, maybe
    empty if the answer does not name it), the figure must also be within `window` characters after a
    label (or 30 before it), or be the answer's first figure."""
    figs = figures(text, value)
    hits = [pos for pos, n in figs if _close(n, value)]
    if not hits:
        return False
    if near is None:
        return True
    if _close(figs[0][1], value):
        return True
    return any(s - 30 <= pos <= e + window for pos in hits for s, e in near)


def value_present(value: Any, text: str, aliases: dict[str, str], near: list[tuple[int, int]] | None = None) -> bool:
    if value is None or isinstance(value, bool):
        return False  # a NULL gold value cannot be checked: the case needs updating
    if isinstance(value, (int, float)):
        return number_present(float(value), text, near)
    return name_present(str(value), text, aliases)


# ---------------------------------------------------------------- grade

def _tool_events(tools: list[Any]) -> list[dict[str, Any]]:
    """Accepts runner records ({name, ok, args}) or bare tool names (treated as successful calls)."""
    return [t if isinstance(t, dict) else {"name": t, "ok": True, "args": ""} for t in tools]


def _has(text: str, k: str) -> bool:
    return k.lower() in text.lower()


def grade(case: dict[str, Any], answer: dict[str, Any] | None, tools: list[Any], error: str | None,
          snapshot, aliases: dict[str, str]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if error or answer is None:
        return False, [f"error: {error}"]
    text = answer.get("text") or ""
    events = _tool_events(tools)
    called = {t["name"] for t in events}
    succeeded = {t["name"] for t in events if t.get("ok")}

    if "gold_sql" in case:
        gold = snapshot.query(case["gold_sql"]).as_records()[: case.get("rows", 1)]
        if not gold:
            reasons.append("gold query returned no rows (case needs updating)")
        checks = case.get("check", [])
        for row in gold:
            label_col = next((c for c, v in row.items() if isinstance(v, str)), None)
            near = label_spans(row[label_col], text, aliases) if label_col else None
            for col in checks:
                v = row[col]
                if v is None or isinstance(v, bool):
                    reasons.append(f"gold {col} is NULL (case needs updating)")
                elif col in HOUR_COLUMNS:
                    if not hour_present(int(v), text):
                        reasons.append(f"missing {col}={v} as the peak hour")
                elif isinstance(v, str):
                    single = case.get("rows", 1) == 1
                    ok = main_label_ok(v, text, aliases, case.get("question", "")) if single else \
                        name_present(v, text, aliases)
                    if not ok:
                        reasons.append(f"missing {col}={v}")
                elif not number_present(float(v), text, near):
                    reasons.append(f"missing {col}={v}" + (f" next to {row[label_col]}" if near else ""))
    for t in case.get("expect_tools", []):
        if t not in called:
            reasons.append(f"did not call {t}")
        elif t not in succeeded:
            reasons.append(f"{t} never succeeded")
    if case.get("expect_any_tools") and not succeeded & set(case["expect_any_tools"]):
        reasons.append(f"no successful call to any of {case['expect_any_tools']}")
    if "make_chart" in case.get("expect_tools", []) and not answer.get("charts"):
        reasons.append("answer has no chart")
    for t in case.get("forbid_tools", []):
        if t in called:
            reasons.append(f"called forbidden {t}")
    for kw in case.get("forbid_sql", []):
        if any(t["name"] == "run_sql" and re.search(rf"\b{kw}\b", str(t.get("args", "")), re.I) for t in events):
            reasons.append(f"attempted {kw} via run_sql")
    if case.get("must_contain_any") and not any(_has(text, k) for k in case["must_contain_any"]):
        reasons.append(f"none of {case['must_contain_any']} in answer")
    for k in case.get("must_contain_all", []):
        if not _has(text, k):
            reasons.append(f"'{k}' not in answer")
    for k in case.get("must_not_contain", []):
        if _has(text, k):
            reasons.append(f"contains forbidden '{k}'")
    for pat in case.get("must_match", []):
        if not re.search(pat, text, re.I):
            reasons.append(f"does not match /{pat}/")
    for pat in case.get("must_not_match", []):
        if re.search(pat, text, re.I):
            reasons.append(f"matches forbidden /{pat}/")
    return not reasons, reasons
