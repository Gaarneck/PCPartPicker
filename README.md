# PC part picker

A project for a website that picks the best PC parts for your build.

It has a Neo4j database with every product from the scraped x-kom data, a command line tool that
keeps it up to date, and a simple website that finds the best builds and lets you browse the parts.

## Setup, step by step

You do not need XAMPP, Apache or a local Neo4j. The website has its own small server, and the
database is already online (Neo4j Aura) and shared by the whole team.

### 1. Install Git and Python 3.10 or newer

| System | What to do |
|---|---|
| Arch Linux | `sudo pacman -S git python` |
| Ubuntu / Debian | `sudo apt install git python3 python3-venv` |
| macOS | `brew install git python` (needs [Homebrew](https://brew.sh)) |
| Windows | Install [Git](https://git-scm.com/downloads) and [Python](https://www.python.org/downloads/). Tick **Add python.exe to PATH** in the Python installer. |

### 2. Download the project

```bash
git clone -b feature/neo4j https://github.com/Gaarneck/BD_project.git
cd BD_project
```

The repository is private, so Git will ask you to sign in to GitHub.

### 3. Create and activate a virtual environment

It keeps the libraries of this project separate from the rest of your system.

Linux / macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Windows (PowerShell):

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
```

Your prompt should now start with `(.venv)`.

### 4. Install the libraries

```bash
python -m pip install -r requirements.txt
```

This installs everything the app needs:

| Library | Used for |
|---|---|
| `neo4j` | connecting to the database |
| `python-dotenv` | reading the database address and password from `.env` |
| `Flask` | the website |
| `requests`, `Unidecode` | the scraper |

### 5. Run the website

```bash
python -m web.app
```

Open <http://localhost:5000> in your browser. The website works while this command is running.
Stop it with Ctrl+C. It restarts by itself when the code changes, for example after `git pull`.

### Next time

Only activate the environment and start the website:

```bash
cd BD_project
source .venv/bin/activate       # Windows: .venv\Scripts\Activate.ps1
python -m web.app
```

### If something does not work

| Problem | Solution |
|---|---|
| `No module named 'dotenv'` (or `flask`, `neo4j`) | The environment is not active, or step 4 was skipped. Repeat steps 3 and 4. |
| `No module named 'web'` | Run the command from the `BD_project` folder. |
| Browser cannot open the page | Check that `python -m web.app` is still running, and use `http`, not `https`. |
| `Address already in use` | The website is already running in another terminal. |
| PowerShell refuses to run `Activate.ps1` | Run `Set-ExecutionPolicy -Scope Process Bypass`, then activate again. |
| `Database error` or a connection error | Aura pauses free databases that are not used. Resume it in the [Aura console](https://console.neo4j.io). |

### Shared database

The database address and password are in `.env`, which is in this repository on purpose, so that
every collaborator can use the app. Keep the repository private. If it ever becomes public, change
the password first, because Git keeps the old one in its history.

**Everyone uses the same database.** The website and `status` / `search` only read it, but
`update` and `restore` change it for the whole team.

## Finding the best builds

Open **Build a PC** on the website and enter a budget. Everything else is optional, and can be set
for each part separately:

| Setting | Meaning |
|---|---|
| The computer is for | Gaming, multi-core work, or both (normal choice). Decides which score counts, see below |
| Maximize performance | Spare money goes to these parts first. Only for the processor, graphics card, memory and drive, because the data has no measure of performance for the rest |
| Class | Budget, midrange or high-end. Kept whenever the budget allows it |
| Highest price | Only products up to this price |
| Buy only from | Only this manufacturer. For graphics cards you can also choose who made the chip |
| I already have | It costs nothing, and everything else is matched to it |

The highest price and manufacturer are **strict**. If nothing fits, the page says which part's limits
are to blame. The class is a **strong preference**: if the budget is too low for everything you
chose, some parts get a lower class instead of an error. Parts that matter least for performance go
first and maximized parts last, and the page says what was changed. You can also set the smallest amount of memory (normally 16 GB) and storage
(normally 500 GB). A build may cost a little more than the budget (5%, you can change it).

You get 3 to 5 builds. If your limits leave almost no choice, there can be fewer:

1. **Best match** for your settings.
2. **Trade-offs**, ordered by how well they match: a faster graphics card, a faster processor, more
   memory, more storage, or a cheaper computer. Each is clearly better in that one thing and gives
   up a reasonable amount elsewhere, for example a slower processor for 32 GB of memory instead of
   16 GB. The page shows what you gain and lose. A trade-off that is not possible is left out.

**Every part is different in every build.** A product repeats only if your limits or the budget leave
no better choice, and then the page says so. Parts you own and a cooler included with the processor
may repeat. Two builds may use different cards with the same graphics chip.

Every build has a processor, graphics card, motherboard, memory, drive, power supply, cooler and
case. If the processor comes with a cooler, that one may be used.

### How it works: a shortest path

```text
(:BuildStep {name: "CPU"}) -[:OPTION {price_pln, performance_cost, rating_cost, level}]-> (a processor)
    -[:NEXT]-> (:BuildStep {name: "GPU"}) -[:OPTION]-> (a graphics card) -[:NEXT]-> ... -> (a case)
```

A path through all 8 steps is one complete computer. A shortest path looks for the smallest sum, so
performance and rating are stored as the distance from the best: 0 is the best product of the step,
1 the worst. The settings change the graph: strict limits remove edges, "maximize" makes the
edges to slow products longer, and so does a class other than the chosen one. The shortest path is the best build. For a trade-off, the edges to
products that do not make it better, or give up too much, are removed as well.

A normal shortest path algorithm knows only the previous product, and it has no budget. The search
in `pcdb/optimizer.py` (A*) also remembers the money left, and checks each new product against all
products already chosen. For its length formula the result is exact, not approximate: a test
compares it with trying every combination.

**Budget, midrange and high-end.** Every product has a `level` from 0 (the most basic of its step)
to 1 (the most advanced). It is a rank:

- processors and graphics cards: speed of the chip in the chosen use;
- memory and drives: size and speed;
- motherboards, power supplies, coolers and cases: 70% price and 30% the average rating of the
  manufacturer, because the data has no direct measure of quality. For power supplies it is the
  price of one watt.

The thirds of the level are the tiers, stored as `(product)-[:IN_TIER]->(:Tier)`. The search uses
the exact level, so nothing changes suddenly at some price. The budget sets a target level:

```text
target = (1 - cheapest possible build / budget) ^ 0.75
```

With today's prices that is about 0.4 for 4,000 PLN, 0.7 for 8,000 PLN and 0.85 for 15,000 PLN. An
edge gets longer the further a product is below the target. When you maximize something, the other
parts aim for only 60% of the target. It is a preference, not a limit.

**Variety.** An edge to a product that was already suggested gets longer than anything else can make
up for. A repeated manufacturer or graphics chip makes it only a little longer.

| To change | Edit |
|---|---|
| Weights of price, performance and rating | `BALANCED` in `pcdb/optimizer.py` |
| Which scores count for each use | `USES` in `pcdb/options.py`, then run `update` |
| How strongly "maximize" works | `MAXIMIZE`, `TARGET_SHARE_OF_OTHERS` in `pcdb/optimizer.py` |
| Which parts lose their class first | `WRONG_CLASS` in `pcdb/optimizer.py` |
| Trade-offs, and how much they may give up | `MIN_...`, `MAX_...` and `CHEAPER` in `pcdb/optimizer.py` |
| Importance of the graphics card, processor, memory and drive | `IMPORTANCE` in `pcdb/optimizer.py` |
| How fast the level grows with the budget | `LEVEL_CURVE` in `pcdb/optimizer.py` |
| How important the level is for each part | `LEVEL_IMPORTANCE` in `pcdb/optimizer.py` |
| Variety | `REPEATED`, `REPEATED_GPU_CHIP`, `REPEATED_BRAND` in `pcdb/optimizer.py` |
| Compatibility rules of a build | `RULES` in `pcdb/optimizer.py` |
| Which products may be suggested | `is_option` and `REQUIRED` in `pcdb/options.py`, then run `update` |

To see part of the graph in the Aura console:

```cypher
MATCH path = (:BuildStep {name: "CPU"})-[:OPTION]->(:CPU)-[:NEXT]->(:BuildStep)
RETURN path LIMIT 20
```

## Commands

```bash
python manage.py check              # validate the files, does not use the database
python manage.py update --dry-run   # show what would change
python manage.py update             # back up, then import
python manage.py status             # number of products in each category
python manage.py search ryzen 7     # find products by name
python -m web.app                   # website at http://127.0.0.1:5000
```

## Scraping new data

With the environment active, in the project folder:

```bash
python -m scraper.xkom          # products, specifications and ratings from x-kom
python -m scraper.blender       # work scores of CPU and GPU chips
python -m scraper.gaming        # gaming scores of CPU and GPU chips
python manage.py update         # put everything into the database
```

| Command | What it does | Time |
|---|---|---|
| `python -m scraper.xkom` | Everything, all categories | 1-2 hours the first time |
| `python -m scraper.xkom cpu gpu` | Only the named categories | 4 minutes (`cpu`) to 30 minutes (`case`) |
| `python -m scraper.xkom --quick` | Only prices and ratings of products already saved | about 7 minutes |
| `python -m scraper.xkom --refresh` | Everything, ignoring the cache | 1-2 hours |

Categories: `cpu`, `mobo`, `gpu`, `ram`, `ssd`, `hdd`, `psu`, `case`, `air_cooler`, `water_cooler`.

- **You can stop it at any time** with Ctrl+C. Product pages already downloaded are kept in
  `scraper/cache/`, so the same command continues where it stopped.
- A file in `data/xkom-scraped/` is replaced only after its whole category was downloaded.
- It makes one request per second on purpose. Do not run several copies at once, x-kom may block you.
- Run `scraper.blender` and `scraper.gaming` after `scraper.xkom`, because they look up the chips
  found in those files. If a new chip has no score because its name differs, add it to `ALIASES` in
  `scraper/blender.py` or `scraper/gaming.py`.

### Where the scores come from

| Data | Source | Stored as |
|---|---|---|
| Customer rating, every category | x-kom, 1-5 stars | `user_rating`, `review_count` on the product |
| CPU and GPU speed in multi-core work | [Blender Open Data](https://opendata.blender.org) | `blender_score` on the shared `Chip` |
| CPU and GPU speed in games, 0-100 | [BottleneckPC](https://bottleneckpc.com/data), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | `gaming_score` on the shared `Chip` |
| Chips missing there | Our estimate from a very similar chip, with the reason, in `estimated_scores.json` and `estimated_gaming_scores.json` in `data/benchmarks/` | The same, with `blender_score_estimated` or `gaming_score_estimated: true` |

When a source gets a real result for an estimated chip, the real one is used automatically.

**The two scores are never mixed into one number.** Blender measures 3D rendering: it is much higher
for NVIDIA than for AMD cards of similar gaming speed, and does not see the advantage of X3D
processors in games. "Gaming" uses only the gaming score and "multi-core work" only Blender. "Both"
is the average of the two distances from the best chip. For work the processor matters more than the
graphics card, otherwise it is the other way round.

- The gaming scale is good for the order of chips, but not for "how many times faster": at the top
  the scores are close together. They are one website's summary of published tests.
- x-kom sells the RTX 3050 with 6 GB and 8 GB under one chip name. It has the score of the slower one.
- A chip without the score needed is not suggested. Workstation cards have no gaming score, so they
  appear only for work.
- A Blender score based on few benchmarks (`blender_benchmark_count`) is less reliable, and so is a
  rating with few reviews.
- BottleneckPC allows free use of its data file, if it is credited. Keep the link on the build page
  and `data/benchmarks/SOURCES.md`. Do not scrape its other pages, the terms do not allow it.

## Updating the database

Run `python manage.py update` after the files in `data/` change. Use `--data path/to/folder` to
import product files from another place.

What happens:

1. **The files are validated.** Any error stops the update before the database is touched.
2. **You see a summary** of new products, price changes and missing products, and confirm it.
   `--yes` skips the question.
3. **The whole database is saved** to `backups/`.
4. **The data is written in one transaction.** If anything fails, all of it is undone.

Products are matched by their x-kom id. Existing ones are updated and new ones are added. Ones no
longer in the files are marked `available: false` and hidden from the lists, or deleted if you use
`--prune`. If a category file is absent, that category is left as it is.

### Why not delete everything and import again?

- If the import failed halfway, the website would be left with an empty or partial database.
- Anything later linked to a product, such as a saved build, would be lost at every update.
- A bad scrape would replace good data.

### Protection against duplicates and bad data

| Situation | Result |
|---|---|
| Same product repeated with identical data | Warning, imported once |
| Same product repeated with different data | Error, nothing is imported |
| Same product in two categories | Error, nothing is imported |
| Missing title, price or product id | Error, nothing is imported |
| Unknown field or unexpected value | Warning, kept as text |
| More than half of a category disappears | Stopped, unless you use `--force` |
| Anything else trying to create a duplicate | Rejected by a uniqueness constraint in Neo4j |

### Backup and restore

```bash
python manage.py backup
python manage.py restore backups/<file>.json.gz
```

Restoring replaces the whole database. The current state is backed up first.
Old backups are never deleted automatically.

## Data model

Each product has the label `Component` and one category label: `CPU`, `Motherboard`, `GPU`, `RAM`,
`SSD`, `HDD`, `PSU`, `Case`, `AirCooler` or `WaterCooler`. Units are part of the property name, for
example `length_mm` or `power_w`.

Compatible parts are connected through a shared node:

```text
(CPU, GPU)               -[:HAS_CHIP]->                 (Chip)
(CPU)                    -[:HAS_SOCKET]->               (Socket)
(Motherboard)            -[:HAS_SOCKET]->               (Socket)
(AirCooler, WaterCooler) -[:SUPPORTS_SOCKET]->          (Socket)
(RAM)                    -[:HAS_MEMORY_TYPE]->          (MemoryType)
(Motherboard)            -[:SUPPORTS_MEMORY_TYPE]->     (MemoryType)
(Motherboard)            -[:HAS_FORM_FACTOR]->          (FormFactor)
(Case)                   -[:SUPPORTS_FORM_FACTOR]->     (FormFactor)
(PSU)                    -[:HAS_PSU_FORM_FACTOR]->      (PSUFormFactor)
(Case)                   -[:SUPPORTS_PSU_FORM_FACTOR]-> (PSUFormFactor)
(every product)          -[:MADE_BY]->                  (Manufacturer)
(GPU)                    -[:HAS_CHIP_MADE_BY]->         (Manufacturer)
(suggested products)     -[:IN_TIER]->                  (Tier)
(BuildStep)              -[:OPTION {costs}]->           (product) -[:NEXT]-> (BuildStep)
```

A `Chip` is shared by all versions of it: every RTX 5080 card is connected to one
`(:Chip {name: "GeForce RTX 5080"})`, which has both scores.

Sizes and power are compared when queried, so they need no connections: graphics card length and
cooler height against the case, and PSU power against the graphics card's recommendation.

Example: motherboards for a given processor, cheapest first.

```cypher
MATCH (:CPU {name: "AMD Ryzen 5 5500 Tray"})-[:HAS_SOCKET]->(:Socket)<-[:HAS_SOCKET]-(m:Motherboard)
WHERE m.available
RETURN m.name, m.price_pln ORDER BY m.price_pln
```

### Known limits

- The level of a case, cooler, motherboard or power supply is based on price and brand, so an
  overpriced product looks better than it is.
- Parts you have can only be chosen from the x-kom products in the database.
- Most coolers do not state how much heat they can handle, so it is estimated from their size.
  Estimated values have `cooling_capacity_estimated: true`.
- If a graphics card does not state the power supply it needs, the value of another card with the
  same chip is used (`min_psu_w`).
- Power connectors of graphics cards and the height of memory under a cooler are not checked.
- Threadripper processors are not suggested, because they need server memory and special coolers.
- A matching socket does not guarantee that the chipset or BIOS supports the processor.
- Files made by the first version of the scraper keep only the first entry of lists such as
  `front_ports` or `fan_mounts`. `manage.py check` warns about them. Scrape again to fix it.
- A pair is not listed as compatible when the needed value is missing from the data.
- Property names are in English. Common values are translated too, but some descriptions are
  still in Polish.

## Project structure

```text
manage.py            command line tool
pcdb/categories.py   categories, their files and connections
pcdb/fields.py       Polish field names -> English property names
pcdb/parsers.py      text -> numbers, booleans, lists; value translations
pcdb/dataset.py      reading and validating the files
pcdb/loader.py       writing to the database
pcdb/backup.py       backup and restore
pcdb/queries.py      queries and compatibility rules
pcdb/options.py      which products may be in a build, and their costs
pcdb/optimizer.py    finding the best builds
pcdb/database.py     connection settings
scraper/xkom.py      products and ratings from x-kom
scraper/blender.py   work scores from Blender Open Data
scraper/gaming.py    gaming scores from BottleneckPC
web/                 website: app.py, templates/*.html, static/
tests/               tests
```

The look of the website is plain HTML, CSS and JavaScript, without any framework or build step:

| To change | Edit |
|---|---|
| Colours, corners, page width | The list at the top of `web/static/style.css` |
| Animations | `web/static/app.js`. The website works without it too |
| Icons | `web/static/icons.svg`, one `<symbol>` per category |
| Drawing of the computer | `web/templates/_computer.html`, one group per part |
| Menu, or something on every page | `web/templates/base.html` |

The icons and the drawing are our own, so they need no credit.

- New field in the data: add a line to `pcdb/fields.py`.
- New category: add its fields to `pcdb/fields.py` and an entry to `pcdb/categories.py`.
- New compatibility rule: add it to `COMPATIBILITY` in `pcdb/queries.py`
  (product pages) and to `RULES` in `pcdb/optimizer.py` (builds).

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

Database tests are skipped by default because **they erase the database they use**. To run them,
start a disposable one. Only local addresses are accepted.

```bash
docker run --rm -d --name neo4j-test -p 127.0.0.1:17687:7687 -e NEO4J_AUTH=neo4j/testpassword neo4j
NEO4J_TEST_URI=bolt://127.0.0.1:17687 NEO4J_TEST_PASSWORD=testpassword python -m pytest
docker stop neo4j-test
```
