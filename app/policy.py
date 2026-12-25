"""Diet and allergen rules. Pure functions: no database, no model. Every cart write, preview and order calls these."""
import re

DIETS = ("veg", "jain", "eggetarian", "nonveg")
_STRICTNESS = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}

ALLERGEN_ALIASES = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "tree_nut": "tree_nut", "tree nut": "tree_nut", "tree nuts": "tree_nut", "nut": "tree_nut", "nuts": "tree_nut",
    "cashew": "tree_nut", "almond": "tree_nut", "walnut": "tree_nut", "pistachio": "tree_nut",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy",
    "gluten": "gluten", "wheat": "gluten",
    "soy": "soy", "soya": "soy",
    "egg": "egg", "eggs": "egg",
    "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish", "crab": "shellfish",
    "fish": "fish", "seafood": "fish",
    # Hinglish (Hindi in Roman letters)
    "mungfali": "peanut", "moongphali": "peanut", "moongfali": "peanut", "mungphali": "peanut",
    "dahi": "dairy", "doodh": "dairy", "dudh": "dairy", "gehu": "gluten", "gehun": "gluten", "maida": "gluten",
    "anda": "egg", "ande": "egg", "jhinga": "shellfish", "machhi": "fish", "machli": "fish", "kaju": "tree_nut", "badam": "tree_nut",
}
# The dataset has no "fish" allergen label and labels can be missing, so names are a second line of defence.
NAME_KEYWORDS = {
    "peanut": ["peanut", "groundnut"],
    "tree_nut": ["almond", "cashew", "walnut", "pistachio", "hazelnut"],
    "shellfish": ["prawn", "shrimp", "crab", "lobster", "squid"],
    "fish": ["fish", "salmon", "tuna", "pomfret", "surmai", "rohu", "bangda", "mackerel"],
    "egg": ["egg", "omelette", "omelet"],
}
# What we can check from the data. Anything else (sesame, mustard...) cannot be verified and the agent says so.
CHECKABLE = {"peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish", "fish"}


def normalize_allergen(raw: str) -> str:
    key = re.sub(r"[\s\-]+", " ", raw.strip().lower()).replace("_", " ")
    return ALLERGEN_ALIASES.get(key, ALLERGEN_ALIASES.get(key.replace(" ", "_"), key.replace(" ", "_")))


def normalize_allergens(items) -> list[str]:
    return sorted({normalize_allergen(a) for a in (items or []) if a and a.strip()})


def strictest_diet(*diets: str | None) -> str:
    valid = [d for d in diets if d in _STRICTNESS]
    return max(valid, key=_STRICTNESS.__getitem__) if valid else "nonveg"


def diet_allows(diet: str, veg_type: str, jain_friendly: bool) -> bool:
    if diet == "jain":
        return veg_type == "veg" and jain_friendly
    if diet == "veg":
        return veg_type == "veg"
    if diet == "eggetarian":
        return veg_type in ("veg", "egg")
    return True


def violations(dish: dict, diet: str, allergens: list[str]) -> list[str]:
    """Reasons this dish is not allowed for this diet and these allergens. Empty means it is fine."""
    reasons: list[str] = []
    if not diet_allows(diet, dish["veg_type"], dish["jain_friendly"]):
        reasons.append(f"not {diet} ({dish['veg_type']}{'' if dish['jain_friendly'] or diet != 'jain' else ', not Jain-friendly'})")
    name = dish["name"].lower()
    for a in allergens:
        if a in (dish.get("allergens") or []) or any(k in name for k in NAME_KEYWORDS.get(a, [])):
            reasons.append(f"contains {a.replace('_', ' ')}")
    return reasons
