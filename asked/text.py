"""Turn text into match tokens: split into words, drop stopwords, reduce words to a stem.

Everything language-specific lives here and is set in the config (see docs/languages.md):

    [languages]
    languages = ["nl", "en"]      # ISO 639-1 codes; the languages you write in
    stemmer = "snowball"          # snowball | light | none
    stopwords = "builtin"         # builtin | iso | none
    extra_stopwords = []          # always dropped
    keep_words = ["test", "run"]  # never dropped, even if a stopword list has them
    cjk_bigrams = false           # Chinese/Japanese/Korean: no spaces, so match on character pairs

snowballstemmer is a dependency; "iso" needs `pip install asked[languages]` (stopwordsiso).
With several languages a word gets the shortest of its stems over those languages, the same on
both sides of a match, so "tabellen" (nl) still meets "tabel" in a mixed Dutch/English log.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

# Short, hand-picked lists. IDF in the matcher already down-weights frequent words, so these only
# need the words that carry no topic at all. stopwords-iso is far larger and also drops words with
# meaning in technical text (en: test, run, value, system, problem, order, group, state, ...).
BUILTIN_STOPWORDS: dict[str, frozenset[str]] = {
    "nl": frozenset("""
        de het een en of maar dat die dit deze is zijn was waren ben bent wordt worden werd
        van voor op in uit aan met naar bij om over tot te ook nog al wel niet geen er hier daar
        ik je jij u we wij ze zij hij mijn mij me jouw jou ons onze hun hen wat wie waar hoe waarom
        wanneer kan kun kunt kunnen moet moeten wil wilt willen zou zouden heb hebt heeft hebben
        dan als zo dus even eens graag aub alsjeblieft gewoon toch maak doe nee oke
        """.split()),
    "en": frozenset("""
        the a an and or but that this these those is are was were be been being of for on in out
        to with by at from as it its i you we they he she my me your our their what who where how
        why when can could should would will do does did have has had not no so if then just please yes okay
        """.split()),
    "fr": frozenset("""
        le la les un une des du de et ou mais que qui quoi ce cet cette ces est sont était être
        en dans sur sous pour par avec sans au aux ne pas plus je tu il elle on nous vous ils elles
        mon ma mes ton ta tes son sa ses notre nos votre vos leur leurs comment pourquoi quand où
        peux peut pouvons pouvez veux veut faut fait faire avoir ai as avons avez ont si alors
        """.split()),
}

# ISO 639-1 -> snowballstemmer algorithm name.
SNOWBALL_NAMES = {
    "ar": "arabic", "hy": "armenian", "eu": "basque", "ca": "catalan", "cs": "czech",
    "da": "danish", "nl": "dutch", "en": "english", "eo": "esperanto", "et": "estonian",
    "fi": "finnish", "fr": "french", "de": "german", "el": "greek", "hi": "hindi",
    "hu": "hungarian", "id": "indonesian", "ga": "irish", "it": "italian", "lt": "lithuanian",
    "ne": "nepali", "no": "norwegian", "fa": "persian", "pl": "polish", "pt": "portuguese",
    "ro": "romanian", "ru": "russian", "sr": "serbian", "es": "spanish", "sv": "swedish",
    "ta": "tamil", "tr": "turkish", "uk": "ukrainian", "yi": "yiddish",
}

WORD = re.compile(r"[\w\-/.]+")
CJK_RUN = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]+")
NOT_A_WORD = re.compile(r"[\d./]")  # numbers, paths, file names, versions: keep as they are


@dataclass(frozen=True)
class TextConfig:
    languages: tuple[str, ...] = ("en",)
    stemmer: str = "snowball"
    stopwords: str = "builtin"
    extra_stopwords: frozenset[str] = field(default_factory=frozenset)
    keep_words: frozenset[str] = field(default_factory=frozenset)
    min_length: int = 3
    cjk_bigrams: bool = False
    # A ticket key like "PROJ-4821" also yields "4821", so either form finds the other.
    ticket_pattern: str | None = r"[a-z][a-z0-9]*-(\d{3,})"


def _missing(pkg: str, option: str) -> ImportError:
    return ImportError(f'{option} needs the package "{pkg}": pip install "asked[languages]"')


def light_stem(w: str) -> str:
    """No dependency: strips a few English endings (errors/error, alerting/alert, locally/local)."""
    if len(w) < 5:
        return w
    for suf in ("ing", "ed", "ly", "es", "s"):
        if w.endswith(suf) and not w.endswith("ss") and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


class Tokenizer:
    def __init__(self, cfg: TextConfig):
        self.cfg = cfg
        self.stop = (self._load_stopwords() | cfg.extra_stopwords) - cfg.keep_words
        self._stems = self._load_stemmer()
        self._ticket = re.compile(cfg.ticket_pattern) if cfg.ticket_pattern else None

    def _load_stopwords(self) -> frozenset[str]:
        langs, source = self.cfg.languages, self.cfg.stopwords
        if source == "none":
            return frozenset()
        if source == "builtin":
            return frozenset().union(*(BUILTIN_STOPWORDS.get(l, frozenset()) for l in langs))
        if source == "iso":
            try:
                import stopwordsiso
            except ImportError:
                raise _missing("stopwordsiso", 'stopwords = "iso"') from None
            return frozenset(stopwordsiso.stopwords(list(langs)))
        raise ValueError(f'stopwords must be builtin, iso or none, not "{source}"')

    def _load_stemmer(self):
        kind = self.cfg.stemmer
        if kind == "none":
            return lambda w: (w,)
        if kind == "light":
            return lambda w: (light_stem(w),)
        if kind == "snowball":
            try:
                import snowballstemmer
            except ImportError:
                raise ImportError('stemmer = "snowball" needs snowballstemmer: pip install asked, '
                                  'or set stemmer = "light"') from None
            unknown = [l for l in self.cfg.languages if l not in SNOWBALL_NAMES]
            if unknown:
                raise ValueError(f"no Snowball stemmer for {unknown}; known: {sorted(SNOWBALL_NAMES)}")
            stemmers = [snowballstemmer.stemmer(SNOWBALL_NAMES[l]) for l in self.cfg.languages]
            # One token per word: the shortest stem over the languages (ties: alphabetical), the same
            # on both sides of a match. Two tokens per word would let one shared word pass the
            # matcher's "at least 2 shared words" rule.
            return lru_cache(maxsize=50_000)(
                lambda w: (min({s.stemWord(w) for s in stemmers}, key=lambda x: (len(x), x)),))
        raise ValueError(f'stemmer must be light, snowball or none, not "{kind}"')

    def _cjk_pairs(self, text: str) -> set[str]:
        out = set()
        for run in CJK_RUN.findall(text):
            out |= {run[i:i + 2] for i in range(len(run) - 1)} or {run}
        return out

    def tokens(self, text: str) -> set[str]:
        text = text.lower()
        out: set[str] = set()
        if self.cfg.cjk_bigrams:
            out |= self._cjk_pairs(text)
            text = CJK_RUN.sub(" ", text)
        for raw in WORD.findall(text):
            w = raw.strip(".-/")
            if len(w) < self.cfg.min_length or w in self.stop:
                continue
            out.update((w,) if NOT_A_WORD.search(w) else self._stems(w))
            if self._ticket and (m := self._ticket.fullmatch(w)):
                out.add(m.group(1))
        return out
