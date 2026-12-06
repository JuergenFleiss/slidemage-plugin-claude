"""Both spellings of the summary task are answered: SlideMage releases before the American spelling ask for
"summarise", later ones for "summarize"."""
from claude.code import route


def test_the_summary_prompt_is_found_under_both_names():
    assert route.PROMPTS["summarize_deck"] == route.PROMPTS["summarise_deck"]  # american-english: allow
