"""Canonical dataset categories and default 1,000-chapter targets shared across backend modules."""

from typing import Dict, List

UNCATEGORIZED_ID = "uncategorized"
UNCATEGORIZED_LABEL = "Non classé"

CANONICAL_CATEGORIES: tuple[dict, ...] = (
    {
        "id": "action_fantasy",
        "label": "Action / Fantasy / System",
        "targets": {"kr": 148, "cn": 117, "en": 64, "total": 329},
    },
    {
        "id": "murim_cultivation",
        "label": "Murim / Cultivation / Historical",
        "targets": {"kr": 84, "cn": 120, "en": 40, "total": 244},
    },
    {
        "id": "modern_drama",
        "label": "Modern / Drama / School / Business",
        "targets": {"kr": 85, "cn": 85, "en": 90, "total": 260},
    },
    {
        "id": "romance_rofan",
        "label": "Romance / Rofan",
        "targets": {"kr": 75, "cn": 53, "en": 67, "total": 195},
    },
    {
        "id": "comedy_parody",
        "label": "Comedy / Parody",
        "targets": {"kr": 23, "cn": 35, "en": 78, "total": 136},
    },
    {
        "id": "thriller_scifi",
        "label": "Thriller / Mystery / Horror / Sci-Fi",
        "targets": {"kr": 20, "cn": 25, "en": 91, "total": 136},
    },
)

VALID_CATEGORY_IDS = frozenset(c["id"] for c in CANONICAL_CATEGORIES)

_EMPTY_CATEGORY_ALIASES = frozenset({
    "",
    UNCATEGORIZED_ID,
    "none",
    "null",
    "non classé",
    "non classe",
    "non_classe",
})


def normalize_category(value: object, *, strict: bool = False) -> str:
    """Normalize a category identifier to a canonical ID or '' for uncategorized."""
    if value is None:
        return ""
    if not isinstance(value, str):
        if strict:
            raise ValueError(f"Invalid category value: {value!r}")
        return ""
    norm = value.strip().lower()
    if norm in _EMPTY_CATEGORY_ALIASES:
        return ""
    if norm in VALID_CATEGORY_IDS:
        return norm
    if strict:
        allowed = ", ".join(sorted(VALID_CATEGORY_IDS))
        raise ValueError(f"Unsupported category: {value!r}. Expected one of: {allowed} (or empty)")
    return ""


def category_key_for_stats(value: object) -> str:
    """Return canonical category ID, or 'uncategorized' when empty/unknown."""
    cat = normalize_category(value, strict=False)
    return cat if cat else UNCATEGORIZED_ID


def get_category_definitions() -> List[Dict]:
    """Return fresh mutable copies of the 6 canonical category definitions."""
    return [
        {
            "id": c["id"],
            "label": c["label"],
            "targets": dict(c["targets"]),
        }
        for c in CANONICAL_CATEGORIES
    ]


def get_target_totals() -> Dict[str, int]:
    """Return overall language and total targets summed across all canonical categories."""
    kr = sum(c["targets"]["kr"] for c in CANONICAL_CATEGORIES)
    cn = sum(c["targets"]["cn"] for c in CANONICAL_CATEGORIES)
    en = sum(c["targets"]["en"] for c in CANONICAL_CATEGORIES)
    total = sum(c["targets"]["total"] for c in CANONICAL_CATEGORIES)
    return {"kr": kr, "cn": cn, "en": en, "total": total}
