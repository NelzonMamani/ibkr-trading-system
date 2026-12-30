# Extracted from NelzonMamani/ibkr-trading-system 192466c8d609f8bad376d84ba985b3ca0f706144
# src/strategies/ross_momentum/policy/catalyst_policy.py
import re
ISSUER_EVENT_MAX_AGE_SECONDS = 6 * 60 * 60
LISTING_COMPLIANCE_EVENT = "LISTING_COMPLIANCE_REGAINED"
_EXCHANGE = r"(?:the\s+)?(?:Nasdaq(?:\s+Stock\s+Market)?|NYSE(?:\s+American|\s+Arca)?|New\s+York\s+Stock\s+Exchange|American\s+Stock\s+Exchange)"
_LISTING_REQUIREMENT = (rf"{_EXCHANGE}(?:['’]s)?\s+(?:(?:continued\s+)?listing\s+(?:rules?|requirements?|standards?)"
                        r"|(?:minimum\s+)?(?:bid\s+price|stockholders?['’]?\s+equity|shareholders?['’]?\s+equity)\s+(?:listing\s+)?(?:rules?|requirements?|standards?))"
                        r"(?:\s+\d[\w().-]*)?")
_LISTING_COMPLETED = (r"\b(?:(?:has\s+)?(?:regained|restored)|regains|restores)\s+(?:full\s+)?compliance\s+with\s+(?:the\s+)?"
                      + _LISTING_REQUIREMENT)
CATALYST_KEYWORDS = {
    "earnings": "EARNINGS",
    "guidance": "EARNINGS",
    "fda": "FDA",
    "approval": "FDA",
    "contract": "CONTRACT",
    "partnership": "CONTRACT",
    "upgrade": "ANALYST_ACTION",
    "downgrade": "ANALYST_ACTION",
    "initiates": "ANALYST_ACTION",
    "press release": "PRESS_RELEASE",
    "ai": "TECH_CATALYST",
    "artificial intelligence": "TECH_CATALYST",
    "crypto": "CRYPTO_CATALYST",
    "bitcoin": "CRYPTO_CATALYST",
    "ev": "EV_CATALYST",
    "electric vehicle": "EV_CATALYST",
    "battery": "EV_CATALYST",
    "defense": "DEFENSE_CATALYST",
    "military": "DEFENSE_CATALYST",
    "quantum": "TECH_CATALYST",
    "semiconductor": "TECH_CATALYST",
    "gpu": "TECH_CATALYST",
}
# Preserve ordinary forms recognized by the established event vocabulary
# without treating short abbreviations as arbitrary substrings of prose.
CATALYST_KEYWORD_FORMS = {
    "approval": ("approval", "approvals"),
    "contract": ("contract", "contracts", "contracted", "contracting"),
    "partnership": ("partnership", "partnerships"),
    "upgrade": ("upgrade", "upgrades", "upgraded"),
    "downgrade": ("downgrade", "downgrades", "downgraded"),
    "press release": ("press release", "press releases"),
    "crypto": ("crypto", "cryptos", "cryptocurrency", "cryptocurrencies"),
    "bitcoin": ("bitcoin", "bitcoins"),
    "ev": ("ev", "evs"),
    "electric vehicle": ("electric vehicle", "electric vehicles"),
    "semiconductor": ("semiconductor", "semiconductors"),
    "gpu": ("gpu", "gpus"),
}
DILUTION_KEYWORDS = {
    "offering",
    "dilution",
    "s-1",
    "s1",
    "atm",
    "registered direct",
}


def classify_headline(title: str) -> str | None:
    for keyword, label in CATALYST_KEYWORDS.items():
        forms = "|".join(re.escape(value) for value in CATALYST_KEYWORD_FORMS.get(keyword, (keyword,)))
        if re.search(rf"(?<![a-z0-9])(?:{forms})(?![a-z0-9])", title.lower()):
            return label
    if re.search(_LISTING_COMPLETED, title, re.I):
        return LISTING_COMPLIANCE_EVENT
    return None


def detect_dilution(title: str) -> bool:
    text = title.lower()
    # A priced private placement may omit the word "offering".
    if re.search(r"\bprivate[\s-]+placements?\b", text):
        return True
    # Short financing abbreviations must not match ordinary words (treatment,
    # aftermath, etc.). Keep established longer offering/dilution forms intact.
    return any((re.search(r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])", text)
                if keyword in {"atm", "s1", "s-1"} else keyword in text)
               for keyword in DILUTION_KEYWORDS)
