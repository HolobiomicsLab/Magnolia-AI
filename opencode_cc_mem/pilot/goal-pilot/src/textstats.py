"""Small text statistics used by the G5 pilot goal.

Three of these functions are wrong on purpose. The goal test says so.
"""

from __future__ import annotations


def word_count(text: str) -> int:
    return len(text.split())


def unique_words(text: str) -> list[str]:
    # Wrong: keeps case and punctuation, so "One" and "one" differ and
    # "two," keeps its comma.
    return sorted(set(text.split()))


def top_word(text: str) -> str:
    # Wrong: returns the longest word, not the most frequent one.
    words = text.split()
    return max(words, key=len)


def average_word_length(text: str) -> float:
    # Wrong: divides by the number of unique words, not all words.
    words = text.split()
    return sum(len(word) for word in words) / len(set(words))
