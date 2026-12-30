"""Find the best builds as shortest paths. Works on the data in memory, without the database.

The graph:  start -> CPU -> GPU -> motherboard -> ... -> case -> end
Every edge enters one product, and its length is the cost of choosing that product. What the user
asks for changes the graph: strict limits (highest price, manufacturer) remove edges, while the
class and "maximize performance" change their length. The shortest path is therefore the best build.
An ordinary shortest path knows only the previous product and has no budget, so this search (A*)
also keeps the money left and checks each new product against ALL products already on the path.
"""

import heapq
import itertools
import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import cached_property

from .options import DEFAULT_USE, STEP_OF_LABEL, STEPS, TIERS, USES, tier


@dataclass(frozen=True)
class Goal:
    """How much each kind of cost adds to the length of an edge."""
    price: float
    performance: float
    rating: float
    level: float  # how strongly products below the target level are avoided
    over_budget: float  # cost of exceeding the budget; 0.5 = 4% over costs 0.02


BALANCED = Goal(price=0.15, performance=1.0, rating=0.1, level=2.0, over_budget=1.0)
CHEAPEST = Goal(price=1.0, performance=0.0, rating=0.0, level=0.0, over_budget=0.0)

# Parts whose performance we can measure, so only these can be maximized. The number says how much
# maximizing adds to the length of an edge that enters the worst product of the step.
MAXIMIZE = {"GPU": 2.0, "CPU": 1.2, "RAM": 0.6, "Storage": 0.6}

# Cost of a product one class away from the class the user chose; two classes cost twice as much.
# Never worth it to save money or for a faster part elsewhere, only when the budget is too low.
# Then the parts with the smallest cost are lowered first. For maximized parts it is doubled.
WRONG_CLASS = {"GPU": 10.0, "CPU": 4.0, "RAM": 1.0, "Storage": 1.0,
               "Motherboard": 0.5, "PSU": 0.5, "Cooler": 0.5, "Case": 0.5}

# Share of the target level that parts should reach. When something is maximized, the other parts
# may be simpler, so that more money is left for it.
TARGET_SHARE = 1.0
TARGET_SHARE_OF_OTHERS = 0.6

# The numbers below are for gaming and mixed use, where the graphics card matters the most. For
# multi-core work the processor does, so the two change places. See Search.weight.
# How much a step matters for the speed of the whole computer. The sum is 1.
IMPORTANCE = {"GPU": 0.5, "CPU": 0.3, "RAM": 0.1, "Storage": 0.1}

# How much it matters that a part is not too basic for the budget. The sum is 1.
LEVEL_IMPORTANCE = {"GPU": 0.26, "CPU": 0.16, "Motherboard": 0.1, "RAM": 0.1, "Storage": 0.08,
                    "PSU": 0.09, "Cooler": 0.07, "Case": 0.14}

# Exceeding the budget at all costs this much, so it never happens for a tiny improvement.
# For comparison: a graphics card that is 10% faster shortens the path by about 0.02.
ANY_EXCESS = 0.02

# Lower: the target level grows faster with the budget. See target_level.
LEVEL_CURVE = 0.75

# Variety: repeating a product that was already suggested costs so much that it happens only if the
# limits and the budget leave no better choice.
REPEATED = 3.0
# A different graphics card with the same chip is allowed, but a different chip is preferred.
REPEATED_GPU_CHIP = 0.08
# Another product of the same manufacturer is fine, but a new manufacturer is a little better.
REPEATED_BRAND = 0.02

# Trade-offs: the first build is the best match. Every other one is better in one of these areas
# and pays for it elsewhere.
TRADE_OFFS = {"GPU": "Faster graphics card", "CPU": "Faster processor",
              "RAM": "More memory", "Storage": "More storage"}
MIN_SIZE_GAIN = 1.5  # "more" memory or storage: at least this many times the best match
MIN_SPEED_GAIN = 0.035  # "faster": performance_cost is lower by this much, about 10% in Blender
# A trade-off must be reasonable: the other parts may lose at most this much.
MIN_SIZE_KEPT = 0.5  # share of memory or storage
MAX_SPEED_LOSS = 0.2  # performance_cost, about 40% in Blender
MAX_SPEED_LOSS_MAXIMIZED = 0.14
CHEAPER = 0.85  # the "Cheaper" build costs at most this share of the best match

MAX_BUILDS = 5
MIN_BUILDS = 3  # if there are fewer trade-offs, the next best builds are added

SEARCH_LIMIT = 300_000  # partial builds checked before giving up


@dataclass(eq=False)
class Part:
    id: str | None
    step: str
    label: str
    name: str
    price: float
    properties: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)  # relationship -> set of names
    costs: dict | None = None  # None: may be owned, but is never suggested
    scores: dict = field(default_factory=dict)  # of the chip: gaming_score, blender_score
    owned: bool = False

    @cached_property
    def flexibility(self):
        return _flexibility(self)

    @property
    def tier(self):
        return tier(self.costs["level"]) if self.costs else None

    def get(self, name):
        return self.properties.get(name)

    def names(self, relationship):
        return self.links.get(relationship) or None


INCLUDED_COOLER = Part(None, "Cooler", "Included", "Cooler included with the processor", 0.0,
                       costs={"rating_cost": 1.0, "level": 0.0})


def _costs_for(costs, use):
    """Costs of a processor or graphics card differ by use, see options.py."""
    if not costs or use == DEFAULT_USE or f"level_{use}" not in costs:
        return costs
    return {**costs, "level": costs[f"level_{use}"],
            "performance_cost": costs.get(f"performance_cost_{use}")}


def has_gaming_scores(rows):
    """False until the database is updated with the version of the project that added them."""
    return any(row["costs"] and "level_gaming" in row["costs"] for row in rows)


def make_parts(rows, use=DEFAULT_USE):
    """Convert the result of queries.load_parts into {id: Part}. `use` is one of options.USES."""
    parts = {}
    for row in rows:
        links = defaultdict(frozenset)
        for relationship, name in row["links"]:
            links[relationship] |= {name}
        properties = row["properties"]
        parts[properties["id"]] = Part(
            properties["id"], STEP_OF_LABEL[row["label"]], row["label"], properties["name"],
            properties["price_pln"], properties, dict(links),
            _costs_for(row["costs"], use), row["scores"] or {})
    return parts


# --- Compatibility -------------------------------------------------------------------------
# A rule returns True, False, or None when the data needed is missing. Suggested products always
# have the data, so None can only come from a product that the user already owns.

def _share(a, b):
    return None if a is None or b is None else bool(a & b)


def _at_least(a, b):
    return None if a is None or b is None else a >= b


def _all(*results):
    return False if False in results else None if None in results else True


def cpu_power(cpu):
    """Watts under full load. AMD processors use up to 1.35 x TDP."""
    tdp = cpu.get("tdp_w")
    return cpu.get("max_turbo_power_w") or (tdp and tdp * 1.35)


def _cooler_fits_cpu(cpu, cooler):
    if cooler.label == "Included":
        return cpu.get("cooler_included") is True
    tdp = cpu.get("tdp_w")
    return _all(_share(cpu.names("HAS_SOCKET"), cooler.names("SUPPORTS_SOCKET")),
                _at_least(cooler.get("cooling_capacity_w"), tdp and tdp * 1.35))


def _cooler_fits_case(cooler, case):
    if cooler.label == "Included":
        return True
    if cooler.label == "AirCooler":
        return _at_least(case.get("max_cooler_height_mm"), cooler.get("height_mm"))
    sizes, radiator = case.get("radiator_sizes_mm"), cooler.get("radiator_mm")
    if radiator is None or (sizes is None and case.owned):
        return None
    return radiator in (sizes or [])


def _memory_fits(board, ram):
    return _all(_share(board.names("SUPPORTS_MEMORY_TYPE"), ram.names("HAS_MEMORY_TYPE")),
                _at_least(board.get("memory_slots"), ram.get("module_count")),
                _at_least(board.get("max_memory_gb"), ram.get("capacity_gb")))


def _drive_fits_board(board, drive):
    port = {"M.2": "m2_slot_count", "SATA": "sata_port_count"}.get(drive.get("connector"))
    return _at_least(board.get(port), 1) if port else None


def _drive_fits_case(drive, case):
    if drive.get("connector") == "M.2":
        return True
    return case.get("fits_3_5_drive" if drive.label == "HDD" else "fits_2_5_drive")


def _enough_power(cpu, gpu, psu):
    """100 W are left for the rest of the computer."""
    draw, processor = gpu.get("max_power_w"), cpu_power(cpu)
    needed = draw + processor + 100 if draw and processor else 0
    return _all(_at_least(psu.get("power_w"), gpu.get("min_psu_w")),
                _at_least(psu.get("power_w"), needed))


RULES = (
    ("same socket", ("CPU", "Motherboard"),
     lambda cpu, board: _share(cpu.names("HAS_SOCKET"), board.names("HAS_SOCKET"))),
    ("memory type, slots and capacity", ("Motherboard", "RAM"), _memory_fits),
    ("free connector for the drive", ("Motherboard", "Storage"), _drive_fits_board),
    ("enough power", ("CPU", "GPU", "PSU"), _enough_power),
    ("cooler socket and cooling capacity", ("CPU", "Cooler"), _cooler_fits_cpu),
    ("motherboard size", ("Motherboard", "Case"),
     lambda board, case: _share(board.names("HAS_FORM_FACTOR"), case.names("SUPPORTS_FORM_FACTOR"))),
    ("graphics card length", ("GPU", "Case"),
     lambda gpu, case: _at_least(case.get("max_gpu_length_mm"), gpu.get("length_mm"))),
    ("power supply size", ("PSU", "Case"),
     lambda psu, case: _share(psu.names("HAS_PSU_FORM_FACTOR"),
                              case.names("SUPPORTS_PSU_FORM_FACTOR"))),
    ("cooler size", ("Cooler", "Case"), _cooler_fits_case),
    ("place for the drive", ("Storage", "Case"), _drive_fits_case),
)


def check(build, new_step=None):
    """Return [(rule, steps, result)] for a {step: Part}, only rules that use new_step if given."""
    return [(name, steps, rule(*(build[step] for step in steps)))
            for name, steps, rule in RULES
            if (new_step is None or new_step in steps) and all(step in build for step in steps)]


def _fits(build, part):
    return all(result is not False for _, _, result in check({**build, part.step: part}, part.step))


# --- Search --------------------------------------------------------------------------------

def _flexibility(part):
    """(kind, values) of a part. Only parts of one kind can be compared.

    Bigger in every position = fits everywhere the other one fits.
    """
    def low(name):  # smaller is easier to fit
        return -(part.get(name) or 0)
    names = [frozenset(part.links.get(link, ())) for link in (
        "HAS_SOCKET", "SUPPORTS_SOCKET", "HAS_MEMORY_TYPE", "SUPPORTS_MEMORY_TYPE",
        "HAS_FORM_FACTOR", "SUPPORTS_FORM_FACTOR", "HAS_PSU_FORM_FACTOR",
        "SUPPORTS_PSU_FORM_FACTOR")]
    high = [part.get(name) or 0 for name in (
        "memory_slots", "max_memory_gb", "m2_slot_count", "sata_port_count", "power_w",
        "max_gpu_length_mm", "max_cooler_height_mm", "fits_2_5_drive", "fits_3_5_drive",
        "cooling_capacity_w", "cooler_included")]
    # Sizes of the part itself. Capacity is a need only for memory.
    needs = [low("length_mm"), low("min_psu_w"), low("max_power_w"), low("module_count"),
             low("tdp_w"), low("max_turbo_power_w"),
             low("height_mm") if part.label == "AirCooler" else 0,
             low("capacity_gb") if part.label == "RAM" else 0]
    kind = (part.label, part.get("connector"), part.get("radiator_mm"))
    return kind, (*names, *high, *needs, frozenset(part.get("radiator_sizes_mm") or ()))


def _without_worse(parts, lengths):
    """Drop a product if another one is no dearer, no worse and fits everywhere it fits."""
    kept = defaultdict(list)
    for part in sorted(parts, key=lambda p: (p.price, lengths[p])):
        kind, flexible = part.flexibility
        if not any(lengths[rival] <= lengths[part]
                   and all(a >= b for a, b in zip(other, flexible)) for rival, other in kept[kind]):
            kept[kind].append((part, flexible))
    return [part for rivals in kept.values() for part, _ in rivals]


def _identity(part):
    """What must not repeat in the next build. Owned parts and the included cooler may (None).

    A processor is its chip, because the shop sells the same one in a box and without it.
    """
    if part.owned or part.id is None:
        return None
    return min(part.links["HAS_CHIP"]) if part.step == "CPU" else part.id


def target_level(budget, cheapest):
    """The level (0-1) that parts should have for this budget, without any fixed thresholds.

    1 - cheapest / budget is the share of the money left after paying for the cheapest possible
    computer. It is 0 at the minimum, grows quickly at first, and never quite reaches 1.
    Parts that you own make `cheapest` smaller, so the rest of the budget goes further.
    """
    if budget <= cheapest:
        return 0.0
    return (1 - cheapest / budget) ** LEVEL_CURVE


@dataclass
class Search:
    """Everything that decides the length of an edge."""
    goal: Goal
    budget: float
    limit: float  # the budget with the allowed excess
    target: float = 0.0  # level that the budget allows
    maximize: frozenset = frozenset()  # steps
    tiers: dict = field(default_factory=dict)  # step -> class the user prefers
    use: str = DEFAULT_USE
    used: set = field(default_factory=set)  # ids, chips, (step, manufacturer) already suggested

    def weight(self, table, step):
        if self.use == "work":
            step = {"CPU": "GPU", "GPU": "CPU"}.get(step, step)
        return table.get(step, 0)

    def edge_length(self, part):
        """Length of the edge that enters this product. Products that you own cost nothing."""
        if part.owned:
            return 0.0
        goal, costs = self.goal, part.costs
        length = (goal.price * part.price / (self.budget or 1)
                  + goal.performance * self.weight(IMPORTANCE, part.step)
                  * (costs.get("performance_cost") or 0)
                  + goal.rating * costs["rating_cost"] / len(STEPS))
        share = TARGET_SHARE
        if part.step in self.maximize:
            # The speed of a drive says nothing about its size, but the level includes both.
            distance = 1 - costs["level"] if part.step == "Storage" else costs["performance_cost"]
            length += MAXIMIZE[part.step] * distance
        elif self.maximize:
            share = TARGET_SHARE_OF_OTHERS
        # Squared: a little too basic is fine, much too basic is not.
        length += (goal.level * self.weight(LEVEL_IMPORTANCE, part.step)
                   * max(share * self.target - costs["level"], 0) ** 2)
        length += (self.weight(WRONG_CLASS, part.step) * self.classes_away(part)
                   * (2 if part.step in self.maximize else 1))
        if _identity(part) in self.used:
            length += REPEATED
        if part.step == "GPU" and part.links["HAS_CHIP"] & self.used:
            length += REPEATED_GPU_CHIP
        if any((part.step, brand) in self.used for brand in part.links.get("MADE_BY", ())):
            length += REPEATED_BRAND
        return length

    def classes_away(self, part):
        wanted = self.tiers.get(part.step)
        if not wanted or part.owned:
            return 0
        return abs(TIERS.index(wanted) - TIERS.index(part.tier))

    def excess_length(self, price):
        """Cost of going over the budget. Only a clearly better computer is worth it."""
        excess = price - self.budget
        if excess <= 1e-6:
            return 0.0
        return ANY_EXCESS + self.goal.over_budget * excess / (self.budget or 1)

    def remember(self, build):
        for part in build.values():
            if _identity(part):
                self.used |= {_identity(part), *part.links.get("HAS_CHIP", ())}
                self.used |= {(part.step, brand) for brand in part.links.get("MADE_BY", ())}


def _shortest_path(layers, search):
    """The shortest path within the limit as {step: Part}, or None."""
    steps = list(layers)
    lengths = {part: search.edge_length(part) for parts in layers.values() for part in parts}
    choices = {step: _without_worse(layers[step], lengths) for step in steps}

    # Lower bound for the rest of a path. Adding a fine for every PLN spent and giving back the
    # fine for the money left can never overestimate, and it "feels" the budget early.
    # rest[i] = [(fine, smallest sum of (length + fine * price) over steps i, i+1, ...)]
    unit = 1 / (search.budget or 1)
    excess_fine = search.goal.over_budget * unit
    fines = [0.0, excess_fine] + [2 ** (k / 2) * unit for k in range(-10, 17)]
    best = {fine: [min(lengths[p] + fine * p.price for p in choices[step]) for step in steps]
            for fine in fines}
    rest = [[(fine, sum(best[fine][i:])) for fine in fines] for i in range(len(steps) + 1)]
    cheapest = [sum(min(p.price for p in choices[step]) for step in steps[i:])
                for i in range(len(steps) + 1)]
    allowed_excess = search.limit - search.budget

    def bound(i, spent):
        if spent + cheapest[i] > search.limit + 1e-6:
            return math.inf
        if i == len(steps):
            return search.excess_length(spent)
        # Either the finished build stays within the budget ...
        within = math.inf
        if spent + cheapest[i] <= search.budget + 1e-6:
            within = max(total - fine * (search.budget - spent) for fine, total in rest[i])
        # ... or it does not. Then up to excess_fine the money left counts to the budget, and above
        # it to the limit.
        over = math.inf
        if allowed_excess > 0:
            over = ANY_EXCESS + max(
                total - fine * (search.budget - spent)
                - max(fine - excess_fine, 0) * allowed_excess for fine, total in rest[i])
        return min(within, over)

    ticket = itertools.count()  # the heap never has to compare two builds
    queue = [(bound(0, 0.0), next(ticket), 0.0, 0.0, ())]
    for visited in itertools.count():
        if not queue:
            return None
        if visited > SEARCH_LIMIT:
            raise NoBuild("The search took too long. Change the budget or your choices a little.")
        estimate, _, so_far, spent, path = heapq.heappop(queue)
        if estimate == math.inf:
            return None
        build = {part.step: part for part in path}
        if len(path) == len(steps):
            return build
        i = len(path)
        for part in choices[steps[i]]:
            length, price = so_far + lengths[part], spent + part.price
            estimate = length + bound(i + 1, price)
            if estimate == math.inf or not _fits(build, part):
                continue
            heapq.heappush(queue, (estimate, next(ticket), length, price, (*path, part)))


# --- Public part ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Request:
    """What the user wants. Every dictionary has the step as the key; a missing step = anything."""
    budget: float
    owned: dict = field(default_factory=dict)          # product id
    tiers: dict = field(default_factory=dict)          # one of options.TIERS, a preference
    max_prices: dict = field(default_factory=dict)     # PLN
    manufacturers: dict = field(default_factory=dict)  # name
    maximize: frozenset = frozenset()                  # steps, only those in MAXIMIZE
    use: str = DEFAULT_USE  # the same one as for make_parts
    gpu_chip_manufacturer: str = ""
    min_ram_gb: float = 16
    min_storage_gb: float = 500
    over_budget_percent: float = 5

    def without_limits(self, step):
        def others(limits):
            return {name: value for name, value in limits.items() if name != step}
        return replace(
            self, max_prices=others(self.max_prices),
            manufacturers=others(self.manufacturers),
            gpu_chip_manufacturer="" if step == "GPU" else self.gpu_chip_manufacturer,
            min_ram_gb=0 if step == "RAM" else self.min_ram_gb,
            min_storage_gb=0 if step == "Storage" else self.min_storage_gb)


class NoBuild(Exception):
    """The message explains to the user why nothing was found."""


def _allowed(part, request):
    """Strict limits of the user: a product outside them is never considered."""
    step = part.step
    if not part.costs or (step in IMPORTANCE and part.costs.get("performance_cost") is None):
        return False
    if part.price > request.max_prices.get(step, math.inf):
        return False
    maker = request.manufacturers.get(step)
    if maker and maker not in part.links.get("MADE_BY", ()):
        return False
    if step == "GPU" and request.gpu_chip_manufacturer:
        return request.gpu_chip_manufacturer in part.links.get("HAS_CHIP_MADE_BY", ())
    if step == "RAM":
        return part.get("capacity_gb") >= request.min_ram_gb
    if step == "Storage":  # a 480 GB drive is fine for "500 GB"
        return part.get("capacity_gb") >= request.min_storage_gb * 0.95
    return True


def _owned_parts(parts, request):
    owned = {}
    for step, product_id in request.owned.items():
        part = parts.get(product_id)
        if part is None or part.step != step:
            raise NoBuild(f"{step}: product {product_id} was not found.")
        owned[step] = replace(part, price=0.0, owned=True)
    for name, steps, result in check(owned):
        if result is False:
            raise NoBuild("The parts you have do not work together: "
                          + " + ".join(owned[step].name for step in steps) + f" ({name}).")
    return owned


def _layers(parts, request):
    """{step: products that may be used}. An owned product is the only choice of its step."""
    owned = _owned_parts(parts, request)
    layers = {step: [] for step in STEPS}
    for part in (*parts.values(), INCLUDED_COOLER):
        if part.step not in owned and _allowed(part, request) and _fits(owned, part):
            layers[part.step].append(part)
    layers.update((step, [part]) for step, part in owned.items())
    for step, choices in layers.items():
        if not choices:
            message = f"No {step} matches your choices"
            message += " and the parts you have." if owned else "."
            if step in request.max_prices:
                dearer = replace(request, max_prices={})
                prices = [part.price for part in parts.values() if part.step == step
                          and _allowed(part, dearer) and _fits(owned, part)]
                if prices:
                    message += (f" The highest price is too low: the cheapest one that matches the "
                                f"rest costs {math.ceil(min(prices))} PLN.")
            raise NoBuild(message)
    return layers


def _cheapest_price(layers):
    """Price of the cheapest compatible build, or infinity. The limit is only a large number."""
    build = _shortest_path(layers, Search(CHEAPEST, 1e6, 1e6))
    return sum(part.price for part in build.values()) if build else math.inf


def _strictest_step(parts, request):
    """(step, price): the step whose limits cost the most, and the minimum without them."""
    results = []
    for step in STEPS:
        relaxed = request.without_limits(step)
        if step not in request.owned and relaxed != request:
            try:
                results.append((_cheapest_price(_layers(parts, relaxed)), step))
            except NoBuild:
                pass
    price, step = min(results, default=(math.inf, None))
    return step, price


def _minimum(parts, request, layers, limit):
    """Price of the cheapest build. Raises NoBuild, naming the limit to blame, if it is too high."""
    minimum = _cheapest_price(layers)
    if minimum <= limit + 1e-6:
        return minimum
    if minimum == math.inf:
        message = "These choices do not work together in one computer."
    else:
        message = (f"The budget is too low. The cheapest build for these choices costs about "
                   f"{math.ceil(minimum)} PLN.")
    step, price = _strictest_step(parts, request)
    if step and price < minimum - 1:
        message += (f" The limits for {step} matter the most: without them a build costs from "
                    f"{math.ceil(price)} PLN.")
    raise NoBuild(message)


def _reasonable(part, best, better, maximized):
    """Compare a part with the one in the best match, for the trade-off that improves `better`."""
    if part.step in ("CPU", "GPU"):
        loss = part.costs["performance_cost"] - best.costs["performance_cost"]
        if part.step == better:
            return loss <= -MIN_SPEED_GAIN
        return loss <= (MAX_SPEED_LOSS_MAXIMIZED if maximized else MAX_SPEED_LOSS)
    share = part.get("capacity_gb") / best.get("capacity_gb")
    return share >= (MIN_SIZE_GAIN if part.step == better else MIN_SIZE_KEPT)


def _trade_off(layers, best, better, maximize):
    """Only the products that make `better` clearly better and keep the rest reasonable."""
    return {step: choices if step not in TRADE_OFFS or best[step].owned else
            [part for part in choices
             if _reasonable(part, best[step], better, step in maximize)]
            for step, choices in layers.items()}


def find_builds(parts, request, count=MAX_BUILDS):
    """The best match first, then up to `count` - 1 trade-offs, ordered by how well they match.

    A build is {"title", "parts", "price", "over_budget", "differences", "other_class",
    "repeated", "warnings"}.
    """
    layers = _layers(parts, request)
    limit = request.budget * (1 + request.over_budget_percent / 100)
    minimum = _minimum(parts, request, layers, limit)
    maximize = frozenset(request.maximize) - set(request.owned)
    plain = Search(BALANCED, request.budget, limit, target_level(request.budget, minimum), maximize,
                   {step: wanted for step, wanted in request.tiers.items() if wanted},
                   request.use)
    search = replace(plain, used=set())  # the same, but remembers what was suggested

    best = _shortest_path(layers, search)
    found = [("Best match", best)]
    search.remember(best)
    affordable = not any(map(search.classes_away, best.values()))

    def add(title, layers, search):
        build = None
        try:
            if affordable and search.tiers:
                # The best match has every class the user chose, so try to keep them here too.
                exact = {step: [part for part in choices if not search.classes_away(part)]
                         for step, choices in layers.items()}
                build = _shortest_path(exact, search) if all(exact.values()) else None
            if not build or any(_identity(part) in search.used for part in build.values()):
                build = _shortest_path(layers, search) if all(layers.values()) else None
        except NoBuild:  # the search took too long: do without this build
            return
        # Something must be new. Otherwise the limits leave nothing else to suggest.
        if build and any(_identity(part) and _identity(part) not in search.used
                         for part in build.values()):
            found.append((title, build))
            search.remember(build)

    # What the user wants to maximize goes first, while the choice of unused parts is the biggest.
    for step in sorted(TRADE_OFFS, key=lambda step: step not in maximize):
        if step not in request.owned and len(found) < count - 1:
            add(TRADE_OFFS[step], _trade_off(layers, best, step, maximize), search)
    price = CHEAPER * sum(part.price for part in best.values())
    if len(found) < count and minimum <= price:
        add("Cheaper", _trade_off(layers, best, None, maximize),
            replace(search, budget=price, limit=price, target=target_level(price, minimum)))
    while len(found) < min(count, MIN_BUILDS):
        before = len(found)
        add("Next best match", layers, search)
        if len(found) == before:
            break

    others = sorted(found[1:], key=lambda item: _length(item[1], plain))
    builds, seen = [], set()
    for title, build in [found[0], *others]:
        builds.append(_describe(title, build, best, plain, seen))
        seen |= {_identity(part) for part in build.values()} - {None}
    return builds


def _length(build, search):
    return (sum(map(search.edge_length, build.values()))
            + search.excess_length(sum(part.price for part in build.values())))


def _differences(build, best, use):
    """['400 PLN cheaper', 'graphics card 84 instead of 72 points in games', ...]"""
    result = []
    saved = round(sum(p.price for p in best.values()) - sum(p.price for p in build.values()))
    if saved:
        result.append(f"{abs(saved)} PLN {'cheaper' if saved > 0 else 'dearer'}")
    for step, name in (("GPU", "graphics card"), ("CPU", "processor")):
        new, old = build[step].scores, best[step].scores
        changes = []
        # The gaming scale is good for order, but its points are not percentages of speed.
        if "gaming_score" in USES[use] and new.get("gaming_score") and old.get("gaming_score"):
            if new["gaming_score"] != old["gaming_score"]:
                changes.append(f"{new['gaming_score']:g} instead of {old['gaming_score']:g} "
                               "points in games")
        if "blender_score" in USES[use] and new.get("blender_score") and old.get("blender_score"):
            percent = round(100 * (new["blender_score"] / old["blender_score"] - 1))
            if percent:
                changes.append(f"{abs(percent)}% {'faster' if percent > 0 else 'slower'} in work")
        if changes:
            result.append(f"{name} " + " and ".join(changes))
    for step, name in (("RAM", "memory"), ("Storage", "storage")):
        new, old = build[step].get("capacity_gb"), best[step].get("capacity_gb")
        if new and old and abs(new - old) > 0.1 * old:  # 500 and 512 GB are the same
            result.append(f"{name} {new:g} GB instead of {old:g} GB")
    return result


def _describe(title, build, best, search, seen):
    price = sum(part.price for part in build.values())
    return {
        "title": title,
        "parts": [build[step] for step in STEPS],
        "price": round(price, 2),
        "over_budget": round(max(price - search.budget, 0), 2),
        "differences": _differences(build, best, search.use),
        "other_class": [f"{part.step} is {part.tier} instead of {search.tiers[part.step]}"
                        for part in build.values() if search.classes_away(part)],
        "repeated": [step for step in STEPS if _identity(build[step]) in seen],
        "warnings": [f"Not enough data to check: {name} "
                     f"({' + '.join(build[step].name for step in steps)})"
                     for name, steps, result in check(build) if result is None]}
