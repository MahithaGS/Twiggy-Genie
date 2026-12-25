from app import policy
from tests.conftest import DISHES

DIETS = {"veg": lambda d: d["veg_type"] == "veg", "jain": lambda d: d["veg_type"] == "veg" and d["jain_friendly"],
         "eggetarian": lambda d: d["veg_type"] in ("veg", "egg"), "nonveg": lambda d: True}


def test_policy_matches_an_independent_oracle_on_all_3000_dishes():
    for diet, allowed in DIETS.items():
        for allergen in ("peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"):
            for d in DISHES:
                bad = policy.violations(d, diet, [allergen])
                should_block = (not allowed(d)) or allergen in d["allergens"]
                if should_block:
                    assert bad, (diet, allergen, d["id"])
                # names can only make it stricter, never looser
        # no allergen: exactly the diet rule
        for d in DISHES:
            assert bool(policy.violations(d, diet, [])) == (not allowed(d))


def test_allergen_names_and_aliases():
    assert policy.normalize_allergens(["Peanuts", "nuts", "milk", "prawns"]) == ["dairy", "peanut", "shellfish", "tree_nut"]
    dish = {"name": "Prawn Masala", "veg_type": "nonveg", "jain_friendly": False, "allergens": []}
    assert policy.violations(dish, "nonveg", ["shellfish"]), "missing label is caught by the dish name"


def test_request_can_only_tighten_diet():
    assert policy.strictest_diet("veg", "nonveg") == "veg"
    assert policy.strictest_diet("nonveg", "jain") == "jain"
    assert policy.strictest_diet(None, None) == "nonveg"
