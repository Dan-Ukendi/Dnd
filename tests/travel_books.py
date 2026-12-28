"""Book files for the travel tests: the same shapes as `source/rules/travel/*.toml`, with the
numbers the rules use and INVENTED wording (no book text). Written to `tmp_path` by the tests."""

from pathlib import Path

PACE = """
kind = "book"
key = "pace"
[[paces]]
key = "fast"
name = "Fast"
per_hour_miles = 4
per_day_miles = 30
effect = "Quick, careless."
[[paces]]
key = "normal"
name = "Normal"
per_hour_miles = 3
per_day_miles = 24
effect = "Steady."
[[paces]]
key = "slow"
name = "Slow"
per_hour_miles = 2
per_day_miles = 18
effect = "Careful."
[passive_modifier]
advantage = 5
disadvantage = -5
[day]
travel_hours_default = 8
pace_order = ["slow", "normal", "fast"]
[mounted_burst]
multiplier = 2
[vehicles.modifiers]
strong_headwind = "speed / 2"
downstream_keelboat_rowboat = "speed + 3"
"""

_TERRAIN = """
[[terrains]]
key = "{key}"
name = "{name}"
max_pace = "{pace}"
encounter_distance = {{ dice = "2d6", multiplier = 10, unit = "feet" }}
foraging_dc = {forage}
navigation_dc = {nav}
search_dc = {search}
habitats = [{habitats}]
"""
TERRAINS = [
    ("arctic", "Arctic", "fast", 20, 10, 10, '"Arctic"'),
    ("coastal", "Coastal", "normal", 10, 5, 15, '"Coastal"'),
    ("desert", "Desert", "normal", 20, 10, 10, '"Desert"'),
    ("forest", "Forest", "normal", 10, 15, 15, '"Forest"'),
    ("grassland", "Grassland", "fast", 15, 5, 15, '"Grassland"'),
    ("hill", "Hill", "normal", 15, 10, 15, '"Hill"'),
    ("mountain", "Mountain", "slow", 20, 15, 20, '"Mountain"'),
    ("swamp", "Swamp", "slow", 10, 15, 20, '"Swamp"'),
    ("underdark", "Underdark", "normal", 20, 10, 20, '"Underdark"'),
    ("urban", "Urban", "normal", 20, 15, 15, '"Urban"'),
    ("waterborne", "Waterborne", "special", 15, 10, 15, '"Coastal", "Underwater"'),
]
TERRAIN = 'kind = "book"\nkey = "terrain"\n' + "".join(
    _TERRAIN.format(key=k, name=n, pace=p, forage=f, nav=v, search=s, habitats=h)
    for k, n, p, f, v, s, h in TERRAINS
)

WEATHER = """
kind = "book"
key = "weather"
[temperature]
die = "1d20"
entries = [
  { range = [1, 14], key = "normal", text = "Usual" },
  { range = [15, 17], key = "colder", text = "Colder" },
  { range = [18, 20], key = "warmer", text = "Warmer" },
]
[wind]
die = "1d20"
entries = [
  { range = [1, 12], key = "none", text = "Still" },
  { range = [13, 17], key = "light", text = "Breezy" },
  { range = [18, 20], key = "strong", text = "Gale", effect = "strong_wind" },
]
[precipitation]
die = "1d20"
entries = [
  { range = [1, 12], key = "none", text = "Dry" },
  { range = [13, 17], key = "light", text = "Drizzle" },
  { range = [18, 20], key = "heavy", text = "Downpour", effect = "heavy_precipitation" },
]
[effects.heavy_precipitation]
name = "Soaking"
[effects.strong_wind]
name = "Gusts"
[effects.extreme_cold]
name = "Biting Cold"
threshold_f = 0
save = { ability = "Constitution", dc = 10 }
[effects.extreme_heat]
name = "Scorching Heat"
threshold_f = 100
save = { ability = "Constitution" }
"""

SURVIVAL = """
kind = "book"
key = "survival"
[[needs]]
size = "Tiny"
water_gallons = 0.25
food_pounds = 0.25
[[needs]]
size = "Small"
water_gallons = 1
food_pounds = 1
[[needs]]
size = "Medium"
water_gallons = 1
food_pounds = 1
[[needs]]
size = "Large"
water_gallons = 4
food_pounds = 4
[[needs]]
size = "Huge"
water_gallons = 16
food_pounds = 16
[[needs]]
size = "Gargantuan"
water_gallons = 64
food_pounds = 64
[exhaustion]
max_level = 6
"""

ENVIRONMENT = """
kind = "book"
key = "environment"
level_bands = ["1-4", "5-10", "11-16", "17-20"]
[[effects]]
key = "slick_moss"
name = "Slick Moss"
save = { ability = "Dexterity", dc = 10 }
[[hazards]]
key = "thorn_wall"
name = "Thorn Wall"
threat = { "1-4" = "nuisance" }
save = { "1-4" = "Dexterity DC 10, 3 (1d6) Piercing", "5-10" = "DC 12" }
[severity_by_level]
"1-4" = { nuisance = "4 (1d8)", deadly = "9 (2d8)" }
"5-10" = { nuisance = "9 (2d8)", deadly = "18 (4d8)" }
"""

ENCOUNTERS = (
    'kind = "book"\nkey = "encounters"\n[xp_budget]\n'
    + "".join(f"{level} = [{level * 10}, {level * 20}, {level * 30}]\n" for level in range(1, 21))
    + """
[attitude]
die = "1d12"
entries = [
  { range = [1, 4], key = "hostile", text = "Hostile" },
  { range = [5, 8], key = "indifferent", text = "Indifferent" },
  { range = [9, 99], key = "friendly", text = "Friendly" },
]
[personality]
die = "1d2"
entries = [{ range = [1, 1], text = "Jumpy" }, { range = [2, 2], text = "Stubborn" }]
"""
)

MOUNTS = """
kind = "book"
key = "mounts_vehicles"
[[mounts]]
name = "Trail Ox"
size = "Large"
speed = "walk 40"
[[vessels]]
name = "River Barge"
speed_mph = 1
inland_only = true
[[vessels]]
name = "Swift Cutter"
speed_mph = 4
"""

BOOKS = {
    "pace.toml": PACE,
    "terrain.toml": TERRAIN,
    "weather.toml": WEATHER,
    "survival.toml": SURVIVAL,
    "environment.toml": ENVIRONMENT,
    "encounters.toml": ENCOUNTERS,
    "mounts-vehicles.toml": MOUNTS,
}


def write_books(folder: Path, **replace: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in {**BOOKS, **replace}.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder
