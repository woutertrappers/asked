import pytest

from asked.text import TextConfig, Tokenizer


def tok(**kw) -> Tokenizer:
    return Tokenizer(TextConfig(**kw))


def test_builtin_drops_stopwords_of_each_language():
    t = tok(languages=("nl", "en"), stemmer="light")
    assert t.tokens("Waarom faalt de build run in the pipeline?") == {"faalt", "build", "run", "pipeline"}


def test_snowball_is_the_default():
    assert TextConfig().stemmer == "snowball"


def test_light_stem_merges_english_forms():
    t = tok(stemmer="light")
    assert t.tokens("errors alerting") == t.tokens("error alert")


def test_paths_versions_and_numbers_are_not_stemmed():
    t = tok()
    assert {"src/upload.py", "2.4.1"} <= t.tokens("src/upload.py broke in 2.4.1")


def test_ticket_key_also_yields_number():
    assert {"proj-4821", "4821"} <= tok().tokens("see PROJ-4821")


def test_keep_and_extra_words():
    t = tok(extra_stopwords=frozenset({"pipeline"}), keep_words=frozenset({"the"}))
    assert t.tokens("the pipeline") == {"the"}


def test_cjk_bigrams():
    t = tok(cjk_bigrams=True)
    assert t.tokens("数据仓库") == {"数据", "据仓", "仓库"}


def test_unknown_option_is_refused():
    with pytest.raises(ValueError):
        tok(stemmer="porter2000")


def test_snowball_dutch_plural_meets_singular():
    t = tok(languages=("nl", "en"), stemmer="snowball")
    assert t.tokens("tabellen") & t.tokens("tabel")


def test_iso_stopwords_respect_keep_words():
    pytest.importorskip("stopwordsiso")
    t = tok(languages=("en",), stopwords="iso", keep_words=frozenset({"test", "run"}))
    assert t.tokens("run the test") == {"run", "test"}
