from __future__ import annotations

import re

_FILLER_LEAD = re.compile(
    r"^(?:hey dex|hi dex|okay dex|ok dex|dex|hey|um+|uh+|erm?|please|can you|could you|"
    r"would you mind|would you|i would like you to|i'd like you to|i want you to|"
    r"i need you to|okay|ok|so)\b[\s,]*",
    re.I,
)
_FILLER_TRAIL = re.compile(r"[\s,]*\bplease$", re.I)
_HESITATION = re.compile(r"\b(?:um+|uh+|erm?)\b[,]?\s*", re.I)
_TRAIL_PUNCT = " \t.!?,;:"

ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}  # fmt: skip
TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}  # fmt: skip
SCALES = {"hundred": 100, "thousand": 1000}
_NUMBER_WORDS = re.compile(
    r"\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
    r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fourty|fifty|"
    r"sixty|seventy|eighty|ninety|hundred|thousand)\b",
    re.I,
)
_DOT_TLD = re.compile(r"(?<=\w)\s+dot\s+(com|ca|org|net|io|dev|ai|app)\b", re.I)
_PERCENT = re.compile(r"(\d+)\s+percent\b", re.I)
_TOKEN = re.compile(r"\S+")
_EDGE = re.compile(r"^([\"'(\[]*)(.*?)([\"')\].,;:!?]*)$", re.S)
_BREAK = set(",;.!?")


def strip_leading_filler(text: str) -> str:
    prev = None
    while prev != text:
        prev = text
        text = _FILLER_LEAD.sub("", text.lstrip()).lstrip()
    return text


def _is_number_word(w: str) -> bool:
    return w in ONES or w in TENS or w in SCALES or w == "oh"


def _group_value(words: list[str]) -> int:
    if any(w in SCALES for w in words):
        total = 0
        current = 0
        for w in words:
            if w == "and":
                continue
            if w in SCALES:
                if w == "hundred":
                    current = (current or 1) * 100
                else:
                    total += (current or 1) * 1000
                    current = 0
            elif w in TENS:
                current += TENS[w]
            else:
                current += ONES.get(w, 0)
        return total + current
    digits = ""
    i = 0
    while i < len(words):
        w = words[i]
        if w == "oh":
            digits += "0"
        elif w in TENS:
            val = TENS[w]
            if i + 1 < len(words) and words[i + 1] in ONES and 1 <= ONES[words[i + 1]] <= 9:
                val += ONES[words[i + 1]]
                i += 1
            digits += str(val)
        else:
            digits += str(ONES[w])
        i += 1
    return int(digits)


def _fold_numbers(text: str, min_run: int) -> str:
    if not _NUMBER_WORDS.search(text):
        return text
    toks = list(_TOKEN.finditer(text))
    parts: list[tuple[str, str, str]] = []
    for m in toks:
        em = _EDGE.match(m.group(0))
        assert em is not None
        parts.append((em.group(1), em.group(2), em.group(3)))
    out: list[str] = []
    i = 0
    n = len(parts)
    while i < n:
        j = i
        run: list[str] = []
        while j < n:
            core = parts[j][1].lower()
            nxt = parts[j + 1][1].lower() if j + 1 < n else ""
            if _is_number_word(core) and (core != "oh" or run):
                run.append(core)
            elif (
                core == "and" and run and run[-1] in SCALES and _is_number_word(nxt) and nxt != "oh"
            ):
                run.append(core)
            else:
                break
            ended = bool(parts[j][2]) and parts[j][2][0] in _BREAK
            j += 1
            if ended:
                break
        words = [w for w in run if w != "and"]
        while run and run[-1] == "and":
            run.pop()
        if len(words) >= min_run and words:
            consumed = len(run)
            value = _group_value(words)
            first, last = parts[i], parts[i + consumed - 1]
            out.append(f"{first[0]}{value}{last[2]}")
            i += consumed
        else:
            p = parts[i]
            out.append(f"{p[0]}{p[1]}{p[2]}")
            i += 1
    return " ".join(out)


def number_fold(text: str) -> str:
    return _fold_numbers(text, 1)


def normalize(text: str) -> str:
    text = " ".join(text.split())
    text = _HESITATION.sub("", text)
    text = _DOT_TLD.sub(lambda m: "." + m.group(1).lower(), text)
    text = strip_leading_filler(text)
    text = text.rstrip(_TRAIL_PUNCT)
    text = _FILLER_TRAIL.sub("", text).rstrip(_TRAIL_PUNCT)
    return _PERCENT.sub(r"\1%", _fold_numbers(text, 2))
