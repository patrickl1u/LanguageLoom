"""The token/POS requirement shared by manual selection and startup controls."""

from anki_builder_app.content.corpora.hanlp_filter import card_pos_to_ctb, find_term_match


def target_pos_matches(tagged: list[tuple[str, str]], sentence: str, terms: tuple[str, ...], pos: str) -> bool:
    expected = card_pos_to_ctb(pos)
    aligned = "".join("".join(token.split()) for token, _tag in tagged) == "".join(sentence.split())
    return bool(tagged) and aligned and any(
        (match := find_term_match(tagged, term)) is not None
        and (not expected or match.tag in expected)
        for term in terms
    )
