"""Insurer and TPA profiles.

One entry per insurer. Adding an insurer (or a new name for one) is a change here only.

- keywords: lower-case phrases that identify the insurer anywhere on the card
- prints_emp_id: whether its group cards normally print the Employee ID. When False the
  splitter files the card by card number / family head and HR maps it in the Review queue.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class InsurerProfile:
    name: str
    keywords: Tuple[str, ...]
    prints_emp_id: bool = True


INSURERS: Tuple[InsurerProfile, ...] = (
    # IndusInd General Insurance is the former Reliance General Insurance; cards printed under
    # either name are the same company and are reported under the current name.
    InsurerProfile("IndusInd General", ("indusind general", "indusind insurance", "indusindinsurance",
                                        "reliance general", "reliancegeneral")),
    InsurerProfile("ICICI Lombard", ("icici lombard", "icicilombard")),
    InsurerProfile("Bajaj General", ("bajaj general", "bajaj allianz"), prints_emp_id=False),
    InsurerProfile("Aditya Birla Health", ("aditya birla health", "adityabirla")),
    InsurerProfile("Star Health", ("star health",)),
    InsurerProfile("Niva Bupa", ("niva bupa", "max bupa")),
    InsurerProfile("Care Health", ("care health", "religare health")),
    InsurerProfile("HDFC ERGO", ("hdfc ergo",)),
    InsurerProfile("Tata AIG", ("tata aig",)),
    InsurerProfile("New India Assurance", ("new india assurance",)),
    InsurerProfile("United India", ("united india",)),
    InsurerProfile("Oriental Insurance", ("oriental insurance",)),
    InsurerProfile("National Insurance", ("national insurance",)),
    InsurerProfile("SBI General", ("sbi general",)),
    InsurerProfile("Future Generali", ("future generali", "generali central")),
    InsurerProfile("ManipalCigna", ("manipalcigna", "manipal cigna")),
    InsurerProfile("Royal Sundaram", ("royal sundaram",)),
    InsurerProfile("Go Digit", ("go digit", "godigit")),
    InsurerProfile("Universal Sompo", ("universal sompo",)),
    InsurerProfile("IFFCO Tokio", ("iffco tokio",)),
    InsurerProfile("Chola MS", ("cholamandalam",)),
    InsurerProfile("Liberty General", ("liberty general",)),
    InsurerProfile("Zurich Kotak General", ("zurich kotak", "kotak general", "kotak mahindra general")),
    InsurerProfile("Magma HDI", ("magma",)),
    InsurerProfile("Galaxy Health", ("galaxy health",)),
    InsurerProfile("Narayana Health", ("narayana health insurance",)),
)

# Third-party administrators. Many group cards are printed by the TPA, not the insurer.
TPAS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("Medi Assist", ("medi assist", "mediassist")),
    ("Paramount Health", ("paramount health", "paramounttpa", "paramount tpa")),
    ("FHPL", ("family health plan", "fhpl")),
    ("Vidal Health", ("vidal health", "vidalhealth")),
    ("MDIndia", ("md india", "mdindia")),
    ("Health India", ("health india insurance tpa", "healthindia tpa", "health india tpa")),
    ("Raksha Health", ("raksha health", "raksha tpa")),
    ("Ericson TPA", ("ericson",)),
    ("Heritage Health", ("heritage health",)),
    ("Good Health", ("good health insurance tpa", "good health tpa")),
    ("Safeway TPA", ("safeway",)),
    ("Park Mediclaim", ("park mediclaim",)),
    ("Genins India", ("genins",)),
    ("Volo Health", ("volo health",)),
)


def _norm(text: str) -> str:
    return " ".join((text or "").lower().split())


def detect_insurer(text: str) -> Optional[str]:
    low = _norm(text)
    for prof in INSURERS:
        if any(k in low for k in prof.keywords):
            return prof.name
    return None


def detect_tpa(text: str) -> Optional[str]:
    low = _norm(text)
    for name, keys in TPAS:
        if any(k in low for k in keys):
            return name
    return None


def profile_for(name: Optional[str]) -> Optional[InsurerProfile]:
    for prof in INSURERS:
        if prof.name == name:
            return prof
    return None
