"""Licences of the published rules texts and stat blocks: which credit a source calls for.

`srd-5-2-1` is the credit of the System Reference Document 5.2.1 texts shown in the rules
entries (spells, features, feats, options; `rules_reference.SRD_CREDIT_ANCHOR`): its statement
is the EXACT text its licence page asks for (source/rules/srd/ATTRIBUTION.md); the SRD 5.2.1
forbids any other attribution to Wizards for that material. `srd-5-1` stays for the stat blocks
taken from the SRD 5.1 (its own licence asks for its own statement).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Credit:
    key: str
    name: str
    publisher: str
    licence: str
    licence_url: str
    statement: str
    markers: tuple[str, ...]
    changes: str = ""

    @property
    def anchor(self) -> str:
        return f"credit-{self.key}"


CATALOGUE_NAME = "Open5e"
CATALOGUE_URL = "https://open5e.com"

CREDITS: tuple[Credit, ...] = (
    Credit(
        key="srd-5-2-1",
        name="System Reference Document 5.2.1 (SRD 5.2.1)",
        publisher="Wizards of the Coast",
        licence="Creative Commons Attribution 4.0 International (CC BY 4.0)",
        licence_url="https://creativecommons.org/licenses/by/4.0/legalcode",
        statement=(
            "This work includes material from the System Reference Document 5.2.1 "
            "(“SRD 5.2.1”) by Wizards of the Coast LLC, available at "
            "https://www.dndbeyond.com/srd. The SRD 5.2.1 is licensed under the Creative "
            "Commons Attribution 4.0 International License, available at "
            "https://creativecommons.org/licenses/by/4.0/legalcode."
        ),
        markers=("srd 5.2.1", "srd5.2.1"),
        changes=(
            "Changes made: the text is extracted from the PDF (line breaks and hyphenation "
            "undone, tables rewritten as rows), cut into entries, and some spells are shown "
            "under the name the Player's Handbook prints."
        ),
    ),
    Credit(
        key="srd-5-1",
        name="System Reference Document 5.1 (SRD 5.1)",
        publisher="Wizards of the Coast",
        licence="Creative Commons Attribution 4.0 International (CC BY 4.0)",
        licence_url="https://creativecommons.org/licenses/by/4.0/legalcode",
        statement=(
            "This work includes material taken from the System Reference Document 5.1 "
            "(“SRD 5.1”) by Wizards of the Coast LLC and available at "
            "https://dnd.wizards.com/resources/systems-reference-document. The SRD 5.1 is "
            "licensed under the Creative Commons Attribution 4.0 International License "
            "available at https://creativecommons.org/licenses/by/4.0/legalcode."
        ),
        markers=("srd 5.1", "srd5.1", "5e core rules"),
    ),
    Credit(
        key="a5e",
        name="Level Up Advanced 5th Edition, Monstrous Menagerie",
        publisher="EN Publishing",
        licence="",
        licence_url="",
        statement="",
        markers=("level up", "a5e", "monstrous menagerie"),
    ),
    Credit(
        key="monsters-of-the-multiverse",
        name="Mordenkainen Presents: Monsters of the Multiverse ; Volo's Guide to Monsters",
        publisher="Wizards of the Coast",
        licence="",
        licence_url="",
        statement="",
        markers=("monsters of the multiverse", "motm", "volo's guide"),
    ),
    Credit(
        key="creature-codex",
        name="Creature Codex",
        publisher="Kobold Press",
        licence="",
        licence_url="",
        statement="",
        markers=("creature codex",),
    ),
    Credit(
        key="black-flag",
        name="Black Flag SRD",
        publisher="Kobold Press",
        licence="",
        licence_url="",
        statement="",
        markers=("black flag",),
    ),
)


def credit_for(source: str | None) -> Credit | None:
    text = (source or "").casefold()
    if not text:
        return None
    return next(
        (credit for credit in CREDITS if any(marker in text for marker in credit.markers)), None
    )
