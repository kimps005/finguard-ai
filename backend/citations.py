"""DOC-N aliases for DART receipts, receipt masking and the number guards for LLM text."""

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
import re
from typing import NamedTuple


ALIAS = re.compile(r"DOC-[0-9]+")
CITATION_MARK = re.compile(r"\[DOC-[0-9]+\]|" + ALIAS.pattern)
TAG = re.compile(r"(?<![A-Za-z0-9])(?:DOC|NEWS|P)-[0-9]+(?![0-9])")
TAG_MARK = re.compile(r"\[(?:DOC|NEWS|P)-[0-9]+\]")
RECEIPT = re.compile(r"(?<![0-9])[0-9]{14}(?![0-9])")
RECEIPT_PLACEHOLDER = "(공시번호 생략)"
# A leading minus counts as a sign ("-3,900원", "95-3,900원") unless a letter precedes it: P-2, DOC-1, NEWS-3.
NUMBER = re.compile(r"(?:(?<![A-Za-z])(-)|(?<![0-9.,A-Za-z-]))"
                    r"([0-9][0-9,]*(?:\.[0-9]+)?)(?:\s?([천만억]))?(?:\s?(원|주|%))?(년)?")
_PERIOD_SUFFIX = tuple("간일차봉선째")
# A firm buy/sell order, as opposed to a "검토"/"고려" condition: imperative endings ("매수하세요",
# "사세요", "팔아야 합니다") and emphasized verbs ("반드시 … 매수", "꼭 사세요"). "사라지다" is not "사라",
# and "매수하라는 뜻은 아니다" quotes rather than gives an order.
_ORDER_VERB = (r"(?:(?:매수|매도)\s*(?:하세요|하십시오|하시길|(?:해라|하라)(?![는고]))"
               r"|사세요|파세요|사라(?![지져진졌질])|팔아라|(?:사야|팔아야)\s*(?:합니다|해요))")
DEFINITIVE_ORDER = re.compile(
    rf"(?:{_ORDER_VERB}|(?:반드시|무조건|지금\s*바로|당장|꼭)\s*.{{0,6}}?(?:{_ORDER_VERB}|매수|매도|사야|팔아야))"
    r"(?![^.!?\n]{0,6}?(?:검토|고려))")


HYPED_ORDER = re.compile(
    rf"(?:반드시|무조건|지금\s*바로|당장|꼭)\s*.{{0,6}}?(?:{_ORDER_VERB}|매수|매도|사야|팔아야)"
    r"(?![^.!?\n]{0,6}?(?:검토|고려))")
# A buy/sell call must lean on a price fact or a filing; news alone is not enough.
ORDER_BASIS = ("P-", "DOC-")


def definitive_order(text: str) -> bool:
    """True when `text` gives a firm buy/sell order rather than a condition to review."""
    return bool(DEFINITIVE_ORDER.search(text))


def grounded_order(text: str, tags) -> bool:
    """True when a buy/sell call cites a [P-n] or [DOC-n] tag and claims no certainty (반드시·무조건·당장·꼭)."""
    return not HYPED_ORDER.search(text) and any(tag.startswith(ORDER_BASIS) for tag in tags)
# Counter words after a plain number ("10거래일", "3개", "2배", "5위") mark a count, not a price.
_COUNTERS = tuple("일거개배위회번분시초차명건월")
_NEAR_LOW, _NEAR_HIGH = Decimal("0.5"), Decimal("1.5")
_MULTIPLIER = {"천": Decimal(1000), "만": Decimal(10000), "억": Decimal(10) ** 8}


def mask_receipts(text: str) -> str:
    """Hide 14-digit DART receipt numbers so an LLM can cite filings only by alias."""
    return RECEIPT.sub(RECEIPT_PLACEHOLDER, text)


class AliasBook:
    """Number receipts DOC-1, DOC-2, ... in first-seen order within one citation namespace.

    Each prompt needs its own book: a worker's DOC-1 and the synthesizer's DOC-1 may
    name different filings, and the guardrail resolves aliases against one book only.
    """

    def __init__(self):
        self._aliases: dict[str, str] = {}

    def alias(self, receipt: str) -> str:
        return self._aliases.setdefault(receipt, f"DOC-{len(self._aliases) + 1}")

    def document(self, row: dict) -> dict:
        """Turn a retrieved chunk row into the masked document a prompt may carry."""
        return {"source": self.alias(row["rcept_no"]), "title": mask_receipts(row["report_nm"]),
                "text": mask_receipts(row["chunk_text"])}


def with_rounded(values) -> set[Decimal]:
    """Each value and its whole-won rounding, the forms an LLM may legitimately quote."""
    out = set()
    for value in values:
        out.add(value)
        out.add(value.to_integral_value(ROUND_HALF_UP))
    return out


def _near(value: Decimal, prices) -> bool:
    return any(price * _NEAR_LOW <= value <= price * _NEAR_HIGH for price in prices)


def _large(raw: str) -> bool:
    """A plain number written with a comma or four or more integer digits reads as a price."""
    return "," in raw or len(raw.split(".")[0]) >= 4


def _parts(text: str):
    """(match, absolute value, multiplier) of each NUMBER match, skipping years, counts and period words."""
    for match in NUMBER.finditer(text):
        _, raw, mult, unit, year = match.groups()
        digits = raw.replace(",", "")
        if not (unit or mult) and (year or (not _large(raw) and text[match.end():match.end() + 1] in _COUNTERS)):
            continue  # a year ("2026년") or a small count ("10거래일"), never a price
        if unit == "주" and not mult and (raw == "2" or text[match.end():match.end() + 1] in _PERIOD_SUFFIX):
            continue  # "2주" is the card horizon; "3주간", "10주선" are periods, not share counts
        scale = _MULTIPLIER.get(mult, Decimal(1))
        yield match, Decimal(digits) * scale, scale


def _figures(text: str, near=()):
    """(written form, absolute value) of each price-like figure: a unit, a multiplier or a large plain number.

    A compound Korean amount reads as one figure: "101만4000원" and "101만 4,000원" are 1,014,000 and
    "1억2000만원" is 120,000,000. A part joins the amount before it when it directly follows a unitless
    multiplier and stays below it. A small plain number within ±50% of a price in `near` (a current price)
    is price-like too, so "785 부근" counts for a sub-1,000원 stock.
    """
    parts = list(_parts(text))
    i = 0
    while i < len(parts):
        first, value, scale = parts[i]
        last = first
        while (i + 1 < len(parts) and last[4] is None and scale > 1 and not parts[i + 1][0][1]
               and text[last.end():parts[i + 1][0].start()] in ("", " ") and parts[i + 1][1] < scale):
            i += 1
            last, part, scale = parts[i]
            value += part
        i += 1
        raw, mult, unit = first[2], first[3], last[4]
        if last is first and not (unit or mult) and not _large(raw):
            if not _near(Decimal(raw), near):
                continue  # plain small number, not a price-like figure
        yield text[first.start():last.end()].strip(), value


def unlisted_number(text: str, allowed: set[Decimal], near=()) -> str | None:
    """The first price-like figure not in `allowed`, as written; None when all are listed.

    Figures compare by absolute value, so a listed -16.67 allows "-16.67%" and "16.67% 손실".
    `near` holds current prices that make small plain numbers around them price-like.
    """
    listed = {abs(value) for value in allowed}
    return next((written for written, value in _figures(text, near) if value not in listed), None)


# --- every number of a chat claim, with its unit -------------------------------------------------

PERIOD = "기간"
CODE = "code"
COUNTS = ("개", "가지", "건", "곳", "명", "회", "번", "위", "차", "단계", "번째")
_SCALE = {"십": 10, "백": 100, "천": 1000, "만": 10 ** 4, "억": 10 ** 8, "조": 10 ** 12}
_DATE = re.compile(r"(?<![0-9])([0-9]{4})[-./]([0-9]{1,2})[-./]([0-9]{1,2})(?![0-9])"
                   r"|(?<![0-9:])([0-9]{1,2}):([0-9]{2})(?![0-9])")
_AMOUNT = re.compile(
    r"(?:(?<![0-9A-Za-z.,%)])([+\-−△]))?(?<![0-9A-Za-z])([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)"
    r"(?:\s?([십백천]?[만억조]|천|백))?"
    r"(?:\s?(퍼센트\s?포인트|%\s?포인트|%p|%|퍼센트|원|배(?![당정포])|거래일|영업일|개월|분기|시간|주(?=년)|주|년|월|일"
    r"|시(?!장)|분|초(?!과)|봉|가지|단계|번째|개|건|곳|명|회(?!사)|번|위|차|점|포인트|달러|엔|유로|위안|톤|대"
    r"|[A-Za-z]{1,4}))?")
_PERIODS = ("거래일", "영업일", "개월", "분기", "시간", "년", "월", "일", "시", "분", "초", "봉")
_WEEKS = re.compile(r"간|일|차|봉|선|째|\s*(?:안에|뒤|이내|동안|사이|만에|연속|(?:후|내|전)(?:에|부터|까지|(?![가-힣]))|"
                    r"신고가|신저가|최고가|최저가)")
_MAX_WEEKS = 520  # more is a share count whatever follows it
_RANGE = re.compile(r"\s*[~∼–−-]\s*")


class Number(NamedTuple):
    value: Decimal  # absolute
    unit: str  # "" when none is written; percent points read as "%"
    sign: str  # "+", "-" or ""
    step: Decimal = Decimal(1)  # the place of the last written digit: 0.1 in "4.5배", 10000 in "1,224만 주"


def _scale(mult) -> Decimal:
    scale = Decimal(1)
    for char in mult or "":
        scale *= _SCALE[char]
    return scale


def numbers(text: str) -> list[Number]:
    """Every number in `text` with its unit and sign: amounts, multiples, percents, dates and counts.

    "1조 2,200억원" is one number and "3~5만원" is two. Digits inside a word ("HBM4") and tags are not numbers.
    """
    text = TAG.sub(lambda m: " " * len(m[0]), text)
    found = [Number(Decimal(part), PERIOD, "") for m in _DATE.finditer(text) for part in m.groups() if part]
    # A date's separators must not read as signs or ranges.
    text = _DATE.sub(lambda m: " " * len(m[0]), text)
    parts = [(m, Decimal(m[2].replace(",", "")) * _scale(m[3]), _scale(m[3])) for m in _AMOUNT.finditer(text)]
    i, later = 0, []
    while i < len(parts):
        first, value, scale = parts[i]
        last = first
        while (i + 1 < len(parts) and not last[4] and scale > 1 and not parts[i + 1][0][1]
               and text[last.end():parts[i + 1][0].start()] in ("", " ") and parts[i + 1][1] < scale):
            i += 1
            last, part, scale = parts[i]
            value += part
        i += 1
        unit, raw = re.sub(r"\s", "", last[4] or ""), first[2]
        if unit.startswith(("%", "퍼센트")):
            unit = "%"
        elif unit in _PERIODS or unit == "주" and not first[3] and (raw == "2" or value <= _MAX_WEEKS and _WEEKS.match(text, last.end())):
            unit = PERIOD
        elif unit.isascii():
            unit = unit.lower()
        if not unit and not first[3] and re.fullmatch(r"0[0-9]{5}", raw):
            unit = CODE
        sign = {"+": "+", "-": "-", "−": "-", "△": "-"}.get(first[1] or "", "")
        step = Decimal(1).scaleb(-len(last[2].partition(".")[2])) * scale
        later.append((first, last, Number(value, unit, sign, step)))
    for (_, last, number), following in zip(later, [*later[1:], None]):
        # "3~5만원", "1~2주": the first end of a range takes the second one's scale and unit.
        if following and not number.unit and _RANGE.fullmatch(text, last.end(), following[0].start()):
            scale = _scale(following[0][3]) if not last[3] else 1
            number = Number(number.value * scale, following[2].unit, number.sign, number.step * scale)
        found.append(number)
    return found


def _rounds_to(number: Number, other: Number) -> bool:
    """True when `number` is `other` rounded or cut at the last digit written.

    Won amounts round to the whole won only: "3천원대" is not 3,500원. Dates and bare numbers stay exact.
    """
    if number.step <= other.step or not number.value or number.unit in ("", PERIOD, CODE):
        return False
    if number.unit != other.unit and not (number.unit == "%" and not other.unit):
        return False
    modes = (ROUND_HALF_UP,) if number.unit == "원" else (ROUND_HALF_UP, ROUND_DOWN)
    if number.unit == "원" and number.step != 1:
        return False
    places = other.value / number.step
    if places < 1:
        return False
    # Rounding may not change much of the value: 4.52배 is not "5배" and 1.69% is not "1%".
    return (abs(other.value - number.value) * 50 <= other.value
            and any(places.to_integral_value(mode) * number.step == number.value for mode in modes))


# --- other languages in a chat claim -------------------------------------------------------------

# Han ideographs (with compatibility forms and extensions) and kana: "当日 시세", "Said明的 자료".
FOREIGN_SCRIPT = re.compile(r"[぀-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ"
                             r"\U00020000-\U0003134f]+")
_LATIN = re.compile(r"[A-Za-z]+")
# Units and symbols an amount may carry: "%p", "3x", "10bp", "2nm", "100GWh".
_UNITS = frozenset("""p x bp pt pp kg km mm cm nm um ml kw mw gw kwh mwh gwh twh mb gb tb pb hz ghz mhz
                      fps vs usd krw jpy eur cny""".split())


def _latin_ok(word: str, at: int, text: str, known) -> bool:
    if word.isupper() or word.lower() in known or word.lower() in _UNITS:
        return True  # an acronym (CB, HBM, ETF), a word from the question or the sources, or a unit
    if len(word) == 1 or at and text[at - 1].isdigit():
        return True  # a symbol or a unit glued to a number ("3x", "5nm")
    return any(c.isupper() for c in word[1:])  # a brand written in camel case (iPhone, eSIM)


def foreign_fragment(text: str, source: str) -> str | None:
    """The first piece of another language in a Korean claim, as written; None when there is none.

    Han and kana pass only when `source` (the question and the cited evidence) has the same run.
    A Latin word passes when it is an acronym, a unit or symbol, a camel-case brand or a word `source`
    has; an ordinary English word the model slipped in ("fear", "Said") does not. Tags are not words.
    """
    text = TAG.sub(lambda m: " " * len(m[0]), text)
    for match in FOREIGN_SCRIPT.finditer(text):
        if match[0] not in source:
            return match[0]
    known = {word.lower() for word in _LATIN.findall(source)}
    for match in _LATIN.finditer(text):
        if not _latin_ok(match[0], match.start(), text, known):
            return match[0]
    return None


def listed(number: Number, pool) -> bool:
    """True when `pool` has the value, as it is or as the claim's digits round it, and no opposite sign.

    A number written without a unit (a table cell, an account figure) stands for any unit.
    """
    return any((not number.sign or not other.sign or number.sign == other.sign) and (
                   number.value == other.value
                   and (number.unit == other.unit or not other.unit or not number.unit and other.unit != PERIOD)
                   or _rounds_to(number, other)) for other in pool)
