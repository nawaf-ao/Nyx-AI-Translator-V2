import pytest

from nyx_ai_translator.pipeline import qa


@pytest.mark.parametrize("text", ["جين'an", "جين’an", "جين-an", "جين‐an", "an'جين", "جين'án"])
def test_partial_latin_transliteration_joined_by_punctuation_is_reported(text):
    assert qa._has_unexpected_script(text, "ar", qa.SCRIPT_SPECS["ar"][1])


@pytest.mark.parametrize("text", ["جين آن", "Jin'an هنا", "بـ-GPS", "تقنية AI", "المتغير-x", "جين 'an'"])
def test_separate_names_acronyms_variables_and_quotes_not_new_false_positives(text):
    assert not qa._has_unexpected_script(text, "ar", qa.SCRIPT_SPECS["ar"][1])
