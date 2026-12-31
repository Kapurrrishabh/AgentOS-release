"""A rule such as "make, then up to seven words, then a poster", that ends for every text.

It was written as ``make(?:\\W+[\\w'-]+){0,7}\\W+poster``. A hyphen can belong to a word or stand
between two, so a line of thirty dashes behind "make" was divided in every way there is, and the
window stood still for minutes. The rules here find exactly the same. They are only written so that
there is one way to read each text: a word goes on over such signs as long as letters follow.
"""

from __future__ import annotations


def near(first: str, last: str, *, signs: str, most: int, least: int = 0, no_word: str = "") -> str:
    """The expression for ``first``, then ``least`` to ``most`` words, then ``last``.

    ``signs`` can belong to a word or stand between two. ``no_word`` must not begin a word, unless
    one of the signs stands before it. ``least`` is 0 or 1.
    """
    begins = rf"(?:(?<=\W[{signs}])|(?!{no_word}))" if no_word else ""
    word = rf"\W++{begins}\w++(?:[{signs}]++\w++)*+"
    ways = [
        rf"(?:{word}){{{least},{most}}}\W++",
        # "price-list": the last one can stand behind such a sign in the middle of a word.
        rf"(?:{word}){{0,{most - 1}}}\W++{begins}\w++(?:[{signs}]++\w++)*?[{signs}]++",
    ]
    if least:
        ways.append(rf"(?=\W\W*?[{signs}]\W)\W++")  # Replace "." with ",": a sign is the word.
    return rf"{first}(?:{'|'.join(ways)}){last}"
