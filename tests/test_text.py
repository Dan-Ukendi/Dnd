"""The one definition of name folding and slugs (`app/text.py`)."""

from app import text


def test_words_drops_accents_capitals_and_punctuation() -> None:
    assert text.words("  L'Épée-Brisée ! ") == "l epee brisee"
    assert text.words("Pürev_Khan") == "purev khan"
    assert text.words("Zone 51, Level 2") == "zone 51 level 2"
    assert text.words("") == ""
    assert text.words("!!!") == ""


def test_name_key_drops_a_leading_article_only() -> None:
    assert text.name_key("Le marché noir") == "marche noir"
    assert text.name_key("L'Arène") == "arene"
    assert text.name_key("Les Tours") == "tours"
    assert text.name_key("Une cour") == "cour"
    assert text.name_key("Lemarche") == "lemarche"
    assert text.name_key("Khara le Noir") == "khara le noir"
    assert text.name_key("") == ""
    assert text.LEADING_ARTICLE_RE.sub("", "la lune") == "lune"


def test_slug_joins_with_dashes_and_accepts_none() -> None:
    assert text.slug("Charm Person (rituel)") == "charm-person-rituel"
    assert text.slug("Épée d'Éclat") == "epee-d-eclat"
    assert text.slug("  --Lay On Hands-- ") == "lay-on-hands"
    assert text.slug("") == ""
    assert text.slug(None) == ""


def test_spaces_keeps_punctuation() -> None:
    assert text.spaces("  Épée,\n  du   ROI! ") == "epee, du roi!"
    assert text.spaces("") == ""


def test_exact_title_keeps_accents() -> None:
    assert text.exact_title("  Épée ") == "épée"
    assert text.exact_title("Épee") == text.exact_title("Épee")
    assert text.exact_title("Épée") != text.exact_title("Epee")


def test_matches_all() -> None:
    assert text.matches_all(["khara", "terrasses"], "khara suld terrasses")
    assert not text.matches_all(["khara", "port"], "khara suld terrasses")
    assert text.matches_all([], "anything")


def test_old_names_are_the_shared_functions() -> None:
    from app import presentation
    from app.services import artefact_split, media
    from app.services.characters import dossiers, play
    from app.services.lore import chronology
    from app.services.people import group_import, person_tags
    from app.services.places import place_links, world
    from app.services.scenes import scene_images

    assert place_links.fold is text.words
    assert place_links.name_key is text.name_key
    assert world.fold_words is text.words
    assert scene_images.fold is text.words
    assert person_tags.fold is text.words
    assert presentation._normalize is text.name_key
    assert play.slug is text.slug
    assert dossiers._slug is text.slug
    assert artefact_split.fold is text.spaces
    assert chronology.fold is text.spaces
    assert media._normalize_title is text.exact_title
    assert group_import._normalize is text.exact_title
    for module in (presentation, place_links, scene_images, world):
        assert module.LEADING_ARTICLE_RE is text.LEADING_ARTICLE_RE
