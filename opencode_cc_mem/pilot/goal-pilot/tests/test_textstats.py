from src.textstats import (
    average_word_length,
    top_word,
    unique_words,
    word_count,
)


def test_word_count():
    assert word_count("one two two three three three") == 6


def test_unique_words():
    assert unique_words("One one TWO two, three!") == ["one", "three", "two"]


def test_top_word():
    assert top_word("a b b c c c") == "c"


def test_average_word_length():
    assert round(average_word_length("aa aa bbb"), 6) == round(7 / 3, 6)
