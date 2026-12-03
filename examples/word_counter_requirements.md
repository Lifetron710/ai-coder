# Word Counter

Build a small Python command-line tool that reads a UTF-8 plain-text file and prints its word counts. Use the standard library at runtime, bundle a local example file, and provide pytest tests and a README.

1. Accept a file path as the only required argument. Accept an optional positive integer `--top N`, defaulting to 5. Reject invalid values with a short error and a nonzero exit status.
2. For this exercise, a word is a maximal sequence of ASCII letters A–Z. Compare words case-insensitively. Digits, punctuation, and whitespace separate words.
3. Print total word count, distinct word count, and up to N word/count pairs. Sort pairs by frequency descending, then alphabetically for ties.
4. For an empty file or one without words, report zero total and zero distinct words. Report missing, unreadable, or invalid UTF-8 files clearly and exit nonzero.
5. Include an offline `example.py` and at least 10 separately collected pytest cases. Cover casing, punctuation, digits, repeated words, ties, limits above and below the number of distinct words, empty input, a missing file, invalid UTF-8, and an invalid limit. Document how to run the command, example, and tests.

For example, with `Red blue, red! Green.` and `--top 2`, expect 4 total words, 3 distinct words, and the pairs `red 2` and `blue 1`.
