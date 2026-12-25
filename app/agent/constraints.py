"""Reads limits out of what the user typed, in code, so they apply even if the model forgets them."""
import re

from .. import policy

_NEG = r"(?:no|without|allerg\w*|avoid|free of|not eat|can'?t eat|cannot eat|can'?t have|cannot have|intolerant to|nahi|nahin|nhi|bina|bina|mat)"
_NON_VEG = re.compile(r"\bnon[\s\-]?veg\w*\b", re.I)
_UNITS_TIME = r"(?:min|mins|minute|minutes|hr|hrs|hour|hours)\b"


def extract(text: str) -> dict:
    """Returns {allergens: [...], diet: str|None, max_total: float|None, max_eta: int|None}."""
    t = " " + text.lower().replace("’", "'") + " "
    allergens: set[str] = set()
    for alias, canon in policy.ALLERGEN_ALIASES.items():
        a = re.escape(alias)
        if (re.search(rf"\b{_NEG}\b[^.,;!?]{{0,30}}\b{a}s?\b", t) or re.search(rf"\b{a}s?\b[^.,;!?]{{0,12}}\b(?:allerg\w*|intoleran\w*)", t)
                or re.search(rf"\b{a}s?[\s\-]free\b", t)
                or re.search(rf"\b{a}s?\b[^.,;!?]{{0,18}}\b(?:nahi|nahin|nhi|mat)\b", t)):   # "mungfali nahi chahiye", "ande mat dalna"
            allergens.add(canon)
    diet = None
    if re.search(r"\bjain\b", t):
        diet = "jain"
    elif re.search(r"\beggetarian\b", t):
        diet = "eggetarian"
    elif re.search(r"\b(vegetarian|veg|pure veg|shakahari|shaakahari)\b", _NON_VEG.sub(" ", t)):
        diet = "veg"
    if re.search(r"\bvegan\b", t):
        diet = "veg"
        allergens |= {"dairy", "egg"}

    max_eta = None
    m = re.search(rf"\b(?:under|within|in|less than|by|before|max(?:imum)?)\s+(\d+)\s*{_UNITS_TIME}", t) \
        or re.search(rf"\b(\d+)\s*{_UNITS_TIME}\s*(?:mein|me|ke andar|andar|tak|ke ander)\b", t)   # "30 minute mein"
    if m:
        n = int(m.group(1))
        max_eta = n * 60 if re.match(r"hr|hour", t[m.end(1):].strip()) else n
    max_total = None
    m = re.search(r"\b(?:under|below|within|less than|upto|up to|max(?:imum)?|budget(?:\s+(?:of|is))?|not more than|at most)\s*(?:rs\.?|₹|inr)?\s*(\d[\d,]*)\b(?!\s*" + _UNITS_TIME + ")", t) \
        or re.search(r"(?:rs\.?|₹|inr)\s*(\d[\d,]*)\s*(?:or less|max|maximum|only)", t) \
        or re.search(r"(?:rs\.?|₹|inr)?\s*(\d[\d,]*)\s*(?:rupay\w*|rupee\w*|rs|rupye)?\s*(?:ke andar|ke ander|se kam|se neeche|ke niche|tak)\b", t)   # "250 ke andar"
    if m:
        max_total = float(m.group(1).replace(",", ""))
    return {"allergens": sorted(allergens), "diet": diet, "max_total": max_total, "max_eta": max_eta}


_YES_WORDS = {"yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "go", "ahead", "place", "it", "the",
              "order", "do", "please", "haan", "kar", "theek", "hai", "ji", "done", "proceed", "absolutely", "definitely", "thanks",
              "han", "ha", "haa", "bilkul", "kardo", "karo", "chalo", "dijiye", "dena", "de", "ho", "jaye", "jaaye", "bhej", "bhejo", "mangwa", "mangwao", "pakka", "sahi"}
_NO_WORDS = {"no", "nope", "nah", "cancel", "stop", "dont", "don't", "not", "now", "never", "mind", "nevermind", "nahi", "nahin", "nhi", "wait",
             "mat", "karo", "rehne", "do", "chhodo", "chodo", "ruko", "abhi", "rahne", "den"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z']+", text.lower())


def is_plain_yes(text: str) -> bool:
    """True only when the WHOLE message is a yes. 'Yes, but make it two' is an edit, and anything with a question mark is a question."""
    if "?" in text:
        return False
    w = _words(text)
    return 0 < len(w) <= 6 and all(x in _YES_WORDS for x in w) and any(x in w for x in ("yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "haan", "han", "haa", "proceed", "done", "go", "kar", "kardo", "absolutely", "definitely", "place", "ahead", "bilkul", "theek", "chalo", "pakka", "dijiye"))


def is_plain_no(text: str) -> bool:
    w = _words(text)
    return 0 < len(w) <= 5 and all(x in _NO_WORDS for x in w)


_CART_REFS = re.compile(r"\b(make it|make that|change it|swap|replace|remove (it|that)|add one more|one more|another one|same again|instead|(do|teen|char|2|3|4) (kar|bana) do|ek aur|aur ek|badal\w*|hata do|isko|isse|yeh wala|ye wala)\b", re.I)
_VAGUE = re.compile(r"^(?:kuch (?:accha|achha|bhi|khana|mangwao|mangwa do)|bhook lagi hai|bhook lagi|i(?:'m| am) hungry|something|anything|surprise me|food|dinner|lunch|breakfast|whatever|i want food|order something|something (nice|good|tasty|yummy)|feed me)[\s\w]{0,15}[.!]?$", re.I)
_SIGNALS = re.compile(r"(?:teekha|chatpata|mithai|meetha|paratha|roti|sabzi|dal|kebab|tikka|ke andar|rupay|rupee|shakahari|biryani|paneer|dosa|chinese|noodle|rice|chicken|prawn|fish|pizza|burger|dessert|sweet|thali|idli|curry|chaat|roll|soup|salad|spicy|veg|jain|under|₹|rs\b|min|restaurant|from\s+\w+)", re.I)


def needs_clarification(text: str, cart_empty: bool, asked_last_turn: bool, history_empty: bool, lang: str = "en") -> str | None:
    """A question to ask instead of acting, or None. One concrete fact is enough to act; after one question we act on what we have."""
    if asked_last_turn:
        return None
    if cart_empty and _CART_REFS.search(text) and not _SIGNALS.search(text):
        return ("Kaunsi dish badalni hai? Abhi aapka cart khaali hai, batao kya mangwana hai." if lang == "hi"
                else "Which dish would you like to change? Your cart is empty right now, so tell me what you'd like to order.")
    if history_empty and not _SIGNALS.search(text) and (_VAGUE.match(text.strip()) or len(_words(text)) <= 2):
        return ("Bilkul! Kya khane ka mann hai: koi cuisine ya dish, teekha ya halka, aur budget kitna hai?" if lang == "hi"
                else "Happy to help! What are you in the mood for: a cuisine or dish, spicy or mild, and roughly what budget?")
    return None


_HINGLISH = re.compile(r"\b(haan|han|nahi|nahin|nhi|kar do|kardo|chahiye|mujhe|mujhko|kuch|accha|achha|bhai|yaar|mein|ke andar|se kam|teekha|bhook|karo|dena|bhejo|mangwa\w*|batao|bina|shakahari|bilkul|theek hai|aur ek|ek aur|badal\w*|rupay\w*|hu|hoon|mera|meri|apna|kaunsi|kya)\b", re.I)


def is_hinglish(text: str) -> bool:
    """Hindi written in Roman letters. Used to answer in kind; the limits themselves are read by `extract` either way."""
    return len(_HINGLISH.findall(text)) >= 1 and bool(re.search(r"[a-z]", text.lower()))
