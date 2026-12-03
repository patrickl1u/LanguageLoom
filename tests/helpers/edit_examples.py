"""Real editor dependencies with an empty learning index at the external port."""

from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker, INITIAL_BEGINNER_POLICY
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from anki_builder_app.languages.chinese.script import to_simplified
from tests.helpers.beginner_forms import FormDictionaryFixture
from tests.helpers.learning_corpora import empty_learning_selection
from tests.helpers.manual_examples import Frequencies


def empty_editor_learning_dependencies(*, language="japanese"):
    ranker = ChineseBeginnerExampleRanker(Frequencies(), to_simplified, INITIAL_BEGINNER_POLICY)
    return {
        "learning": empty_learning_selection(ranker),
        "forms": BeginnerFormPolicy(FormDictionaryFixture()),
        "language_pack_id": language,
    }
