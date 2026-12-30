"""Turn Polish text values from the scraped files into typed properties.

Every parser takes (property_name, raw_text) and returns a dict of properties.
It raises ValueError when the text does not have the expected shape.
"""

import re

# Exact values worth translating. Anything not listed keeps its original text.
VALUES = {
    "tak": "yes", "nie": "no", "brak": "none", "nie dotyczy": "not applicable",
    "nie obsluguje": "not supported", "bez podswietlenia": "none",
    "podswietlane wentylatory": "illuminated fans", "bez ograniczen": "unlimited",
    "tak - brak kolizji": "yes",
    "tak (w pelni chlodzona sekcja zasilania aluminiowym radiatorem)": "full",
    "tak (czesciowo chlodzona sekcja zasilania aluminiowym radiatorem)": "partial",
    # cooling
    "aktywne": "active", "aktywny": "active", "pasywne": "passive", "pasywny": "passive",
    "wodne": "water", "chlodzenie powietrzne": "air", "radiator": "heatsink",
    # PSU cabling
    "modularny": "modular", "niemodularny": "non-modular",
    "pol modularny": "semi-modular", "pół modularny": "semi-modular",
    # materials
    "stal": "steel", "szklo hartowane": "tempered glass", "szkło hartowane": "tempered glass",
    "szklo": "glass", "drewno": "wood", "tworzywo sztuczne": "plastic", "abs": "ABS",
    "aluminium": "aluminium", "miedz": "copper", "miedź": "copper",
    "miedz niklowana": "nickel-plated copper", "metal": "metal",
    "siatka metalowa": "metal mesh", "akryl": "acrylic", "z oknem": "window",
    # colours (the "-o" forms are used in pairs such as "czarno - bialy")
    "czarny": "black", "czarno": "black", "bialy": "white", "bialo": "white", "biale": "white",
    "szary": "gray", "szaro": "gray", "ciemnoszary": "dark gray", "srebrny": "silver",
    "zielony": "green", "zielono": "green", "niebieski": "blue", "czerwony": "red",
    "czerwono": "red", "zloty": "gold", "zolty": "yellow", "fioletowy": "purple",
    "brazowy": "brown", "pomaranczowy": "orange", "bezowy": "beige", "rozowy": "pink",
    "przezroczysty": "transparent", "wielokolorowy": "multicolor",
    # case type
    "serwerowa": "server",
}


def translate(value):
    value = value.strip()
    if value.lower() in VALUES:
        return VALUES[value.lower()]
    for separator in (" - ", " + ", ", "):
        parts = [part.strip().lower() for part in value.split(separator)]
        if len(parts) > 1 and all(part in VALUES for part in parts):
            return separator.join(VALUES[part] for part in parts)
    return value


def text(name, value):
    return {name: translate(value)}


def yes_no(name, value):
    answer = translate(value)
    if answer not in ("yes", "no"):
        raise ValueError(value)
    return {name: answer == "yes"}


def items(name, value):
    """A list, or text separated by commas, without repeated entries.

    A comma between digits is a decimal comma: '3 x 2,5"' stays in one piece.
    """
    parts = value if isinstance(value, list) else re.split(r",(?!\d)|(?<!\d),", value)
    return {name: list(dict.fromkeys(part.strip() for part in parts if part.strip()))}


def _to_number(digits):
    number = float(digits.replace(",", "."))
    return int(number) if number.is_integer() else number


def number(unit=""):
    """'332 mm' -> 332, '40,2 cfm' -> 40.2. Text after the unit is ignored."""

    def parse(name, value):
        match = re.match(r"(\d+(?:[.,]\d+)?)\s*(.*)", value.strip().lower())
        if not match or (match[2] and not (unit and match[2].startswith(unit))):
            raise ValueError(value)
        return {name: _to_number(match[1])}

    return parse


def grouped_integer(name, value):
    """'1 500 000 godz.' or '1,000,000 iops' -> integer."""
    match = re.match(r"\d+(?:[ ,]\d{3})*(?![\d,.])", value.strip())
    if not match:
        raise ValueError(value)
    return {name: int(re.sub(r"[ ,]", "", match[0]))}


def weight(name, value):
    """Weight in grams; the source mixes g and kg."""
    match = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(k?g)", value.strip().lower())
    if not match:
        raise ValueError(value)
    amount = float(match[1].replace(",", ".")) * (1000 if match[2] == "kg" else 1)
    return {name: round(amount, 1)}


def clock(unit):
    """'4.2 ghz (5.3 ghz w trybie turbo)' -> base clock and boost clock."""

    def parse(name, value):
        properties = number(unit)(name, value)
        boost = re.search(rf"\(([\d.,]+)\s*{unit} w trybie (?:turbo|boost)", value.lower())
        if boost:
            properties[name.replace("base_", "boost_")] = _to_number(boost[1])
        return properties

    return parse


def warranty(name, value):
    """'24 miesiace (gwarancja producenta)' -> length and who provides it."""
    match = re.fullmatch(r"(?:(\d+) miesi\w+|do[zżyt]+\w*) \(gwarancja (producenta|sprzedawcy)\)",
                         value.strip().lower())
    if not match:
        raise ValueError(value)
    provider = "manufacturer" if match[2] == "producenta" else "seller"
    length = {"warranty_months": int(match[1])} if match[1] else {"warranty_lifetime": True}
    return {**length, "warranty_provider": provider}
