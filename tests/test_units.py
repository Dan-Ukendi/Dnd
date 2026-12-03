from app.services.units import metric


def test_feet_and_pounds_are_shown_in_metric_with_round_numbers() -> None:
    assert metric("30 ft.") == "9 m"
    assert metric("Speed 25 ft. (walking)") == "Speed 7.5 m (walking)"
    assert metric("Darkvision 120 ft.") == "Darkvision 36 m"
    assert metric("60 feet") == "18 m"
    assert metric("a 5-foot-radius Sphere") == "a 1.5-meter-radius Sphere"
    assert metric("30 ft., 60 ft.") == "9 m, 18 m"
    assert metric("10 lb.") == "5 kg"
    assert metric("weighs 2 pounds") == "weighs 1 kg"


def test_sentences_keep_their_full_stop_and_other_text_is_untouched() -> None:
    assert metric("Range 30 ft. The target") == "Range 9 m. The target"
    assert metric("The spell reaches 30 ft.") == "The spell reaches 9 m."
    assert metric("within 30 ft. of you") == "within 9 m of you"
    assert metric("1 mile") == "1 mile"
    assert metric("9 m") == "9 m"
    assert metric("craft, left") == "craft, left"
    assert metric(None) == ""
