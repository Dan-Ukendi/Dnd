"""Display distances in metres and weights in kilograms.

Data stays exactly as printed in the rules (feet, pounds) so that it matches the D&D rules database;
only the text shown to people is converted, with the usual rounding of French editions:
5 ft. = 1.5 m (so 30 ft. = 9 m, 60 ft. = 18 m) and 1 lb. = 0.5 kg. Miles are left as printed.
"""

import re
from collections.abc import Callable

NUMBER = r"(\d+(?:[.,]\d+)?)"
FOOT_ADJECTIVE_RE = re.compile(NUMBER + r"-(?:foot\b|feet\b|ft\b\.?)", re.I)
FEET_RE = re.compile(NUMBER + r"\s*(?:ft\b(\.)?|feet\b|foot\b)", re.I)
POUNDS_RE = re.compile(NUMBER + r"\s*(?:lbs?\b(\.)?|pounds?\b)", re.I)
SENTENCE_END_RE = re.compile(r"\s*(?:$|\n|[A-Z«\[])")


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def _format(value: float) -> str:
    return f"{round(value, 2):g}"


def feet_to_metres(feet: float) -> float:
    return feet * 0.3


def pounds_to_kilograms(pounds: float) -> float:
    return pounds * 0.5


def _converter(convert: Callable[[float], float], unit: str) -> Callable[[re.Match[str]], str]:
    def replace(match: re.Match[str]) -> str:
        value = f"{_format(convert(_number(match.group(1))))} {unit}"
        # « ... 30 ft. The target » keeps the full stop that ended the sentence.
        # A lone value (« 30 ft. » in a Range field) does not get one.
        at_end = match.end() == len(match.string)
        sentence = len(match.string.split()) > 4
        ends_sentence = bool(match.group(2)) and SENTENCE_END_RE.match(match.string, match.end())
        if ends_sentence and (sentence or not at_end):
            value += "."
        return value

    return replace


def metric(text: str | None) -> str:
    """Convert every « N ft. », « N feet », « N-foot », « N-ft. » and « N lb. » in a text."""
    if not text:
        return text or ""
    text = FOOT_ADJECTIVE_RE.sub(
        lambda match: f"{_format(feet_to_metres(_number(match.group(1))))}-meter", text
    )
    text = FEET_RE.sub(_converter(feet_to_metres, "m"), text)
    return POUNDS_RE.sub(_converter(pounds_to_kilograms, "kg"), text)


def fahrenheit_to_celsius(fahrenheit: float) -> float:
    return (fahrenheit - 32) * 5 / 9


def temperature_label(fahrenheit: float | None) -> str:
    """« 75 °F (24 °C) »: degrees as printed (the DMG prints Fahrenheit), Celsius in brackets."""
    if fahrenheit is None:
        return ""
    return f"{fahrenheit:g} °F ({round(fahrenheit_to_celsius(fahrenheit))} °C)"
