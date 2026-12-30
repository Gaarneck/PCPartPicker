"""Component categories and the shared nodes that connect them.

To support a new file, add one Category to CATEGORIES.
"""

import re
from dataclasses import dataclass
from typing import Callable

from . import fields


@dataclass(frozen=True)
class Link:
    """(component)-[:relationship]->(:target {name}), one per name found."""

    relationship: str
    target: str
    find_names: Callable[[dict], list]


@dataclass(frozen=True)
class Category:
    label: str
    file: str
    title: str
    fields: dict
    own_links: tuple = ()

    @property
    def links(self):
        return (*self.own_links, Link("MADE_BY", "Manufacturer", manufacturer))


FORM_FACTORS = {
    "atx": "ATX",
    "matx": "Micro-ATX", "m-atx": "Micro-ATX", "microatx": "Micro-ATX",
    "mitx": "Mini-ITX", "itx": "Mini-ITX", "mini-itx": "Mini-ITX",
    "eatx": "E-ATX", "e-atx": "E-ATX",
}


def form_factors(names):
    """Same size under one name: mATX = m-ATX = microATX."""
    return list(dict.fromkeys(FORM_FACTORS.get(name.lower(), name) for name in names))


def socket(component):
    name = component.get("socket", "").removeprefix("Socket ")
    return [name] if name else []


def cpu_chip(component):
    """Tray and boxed versions are the same chip."""
    return [re.sub(r"\s+(tray|box|oem)\b.*", "", component["name"], flags=re.I)]


def gpu_chip(component):
    """Every card with, for example, 'GeForce RTX 5080' shares one chip."""
    name = component.get("chipset", "").replace("™", "").strip()
    return [name] if name else []


def ram_memory_type(component):
    """Laptop (SODIMM) and server (RDIMM) modules are separate types; CUDIMM uses the DDR5 slot."""
    match = re.match(r"(DDR\d)( SODIMM| RDIMM)?", component.get("memory_type", ""), re.I)
    if not match:
        return []
    is_server = re.search(r"\b(RDIMM|ECC Reg)\b", component["name"], re.I)
    return [f"{match[1].upper()} RDIMM" if is_server else match[0].upper()]


def motherboard_memory_type(component):
    if socket(component) == ["sTR5"]:
        return ["DDR5 RDIMM"]
    for name in ("supported_memory", "supported_memory_oc"):
        types = [re.match(r"ddr\d", value, re.I) for value in component.get(name, [])]
        if any(types):
            return sorted({match[0].upper() for match in types if match})
    # Some boards have no memory field. These sockets allow only one type.
    # LGA1700 allows both DDR4 and DDR5, so there we do not guess.
    known = {"AM4": "DDR4", "AM5": "DDR5", "1851": "DDR5"}
    return [known[name] for name in socket(component) if name in known]


# Manufacturers whose name is longer than one word, or is written in more than one way.
MANUFACTURERS = {name.split()[0].lower(): name for name in (
    "be quiet!", "Cooler Master", "Fractal Design", "IN WIN", "Lian Li",
    "Raspberry Pi", "Silicon Power")} | {"fsp/fortron": "FSP"}


def manufacturer(component):
    first = component["name"].split()[0]
    return [MANUFACTURERS.get(first.lower(), first)]


def gpu_chip_manufacturer(component):
    chips = (("NVIDIA", r"GeForce|RTX|GTX|Quadro"), ("AMD", "Radeon"), ("Intel", r"\bArc\b"))
    return [name for name, pattern in chips if re.search(pattern, component.get("chipset", ""))]


def psu_form_factor(component):
    """'SFX, ATX 3.1' is an SFX unit: 'ATX 3.1' there is the electrical standard."""
    standard = component.get("standard", "").upper()
    return next(([name] for name in ("SFX-L", "SFX", "ATX") if name in standard), [])


HAS_SOCKET = Link("HAS_SOCKET", "Socket", socket)
SUPPORTS_SOCKET = Link("SUPPORTS_SOCKET", "Socket", lambda c: c.get("supported_sockets", []))

CATEGORIES = (
    Category("CPU", "cpu_result.json", "Processors", fields.CPU,
             (HAS_SOCKET, Link("HAS_CHIP", "Chip", cpu_chip))),
    Category("Motherboard", "mobo_result.json", "Motherboards", fields.MOTHERBOARD, (
        HAS_SOCKET,
        Link("SUPPORTS_MEMORY_TYPE", "MemoryType", motherboard_memory_type),
        Link("HAS_FORM_FACTOR", "FormFactor",
             lambda c: form_factors([c["form_factor"]] if "form_factor" in c else [])),
    )),
    Category("GPU", "gpu_result.json", "Graphics cards", fields.GPU,
             (Link("HAS_CHIP", "Chip", gpu_chip),
              Link("HAS_CHIP_MADE_BY", "Manufacturer", gpu_chip_manufacturer))),
    Category("RAM", "ram_result.json", "Memory", fields.RAM,
             (Link("HAS_MEMORY_TYPE", "MemoryType", ram_memory_type),)),
    Category("SSD", "ssd_result.json", "SSDs", fields.SSD),
    Category("HDD", "hdd_result.json", "Hard drives", fields.HDD),
    Category("PSU", "psu_result.json", "Power supplies", fields.PSU,
             (Link("HAS_PSU_FORM_FACTOR", "PSUFormFactor", psu_form_factor),)),
    Category("Case", "case_result.json", "Cases", fields.CASE, (
        Link("SUPPORTS_FORM_FACTOR", "FormFactor",
             lambda c: form_factors(c.get("supported_form_factors", []))),
        Link("SUPPORTS_PSU_FORM_FACTOR", "PSUFormFactor",
             lambda c: [name.upper() for name in c.get("supported_psu_form_factors", [])]),
    )),
    Category("AirCooler", "air_cooler_result.json", "Air coolers", fields.COOLER,
             (SUPPORTS_SOCKET,)),
    Category("WaterCooler", "water_cooler_result.json", "Water coolers", fields.COOLER,
             (SUPPORTS_SOCKET,)),
)

BY_LABEL = {category.label: category for category in CATEGORIES}
LINK_TARGETS = sorted({link.target for category in CATEGORIES for link in category.links})
