import re


class PatternMatcher:
    def __init__(self, words=None, multi_endings=None):
        """
        Initialize with a list of words and a dictionary of words with optional endings.


        * list of words is stored in a set data structure
        * ending are stored as is.  This will still have the set like support
        * for non-duplicates

        Args:
            words (list): List of words/phrases to match (e.g., ["hello", "world"])
            multi_endings (dict): Dict of words with optional endings (e.g., {"run": ["ning", "s"]})
        """
        self.words = set(words) if words else set()
        self.multi_endings = multi_endings or {}
        self.pattern = self._compile_pattern()

    def _compile_pattern(self):
        """Compile the regex pattern from the current words and multi-endings.

        Names are alternated longest-first. ``\\b(...)\\b`` already prevents a
        prefix name from matching inside a longer one ('context' cannot match
        'context_limit' because '_' is a word character and kills the boundary),
        so this is not a correctness fix -- but alternation order decides which
        branch the engine tries first, and ``self.words`` is a set whose
        iteration order varies between runs. Sorting here keeps the compiled
        pattern stable and makes the longest-match-first intent explicit at the
        place that builds the regex, instead of relying on caller order that
        ``set(words)`` discards.
        """
        # Escape and join simple words, longest first
        escaped_words = [
            re.escape(word)
            for word in sorted(self.words, key=lambda w: (-len(w), w))
        ]

        # Handle multi-endings (e.g., "run(ning|s)?")
        multi_patterns = []
        for word, endings in sorted(
            self.multi_endings.items(), key=lambda item: (-len(item[0]), item[0])
        ):
            escaped_word = re.escape(word)
            endings_pattern = "|".join(endings)
            multi_patterns.append(f"{escaped_word}({endings_pattern})?")

        # Combine all patterns
        all_patterns = escaped_words + multi_patterns
        pattern_str = r"\b(" + "|".join(all_patterns) + r")\b"
        ########################################## 
        # print("pattern_str: ", pattern_str )
        # debug print if needed 
        ##########################################
        return re.compile(pattern_str, re.IGNORECASE)

    # Dynamic mutation and matches() API - designed but never used in
    # production. PatternMatcher is built once at construction and only
    # .pattern is accessed. Commented out 2026-09-15.
    # def add_word(self, word):
    #     """Add a single word and recompile the pattern."""
    #     self.words.add(word)
    #     self.pattern = self._compile_pattern()
    #
    # def add_words(self, words):
    #     """Add multiple words and recompile the pattern."""
    #     self.words.update(words)
    #     self.pattern = self._compile_pattern()
    #
    # def add_multi_ending_word(self, word, endings):
    #     """Add a word with optional endings and recompile the pattern."""
    #     self.multi_endings[word] = endings
    #     self.pattern = self._compile_pattern()
    #
    # def matches(self, input_string):
    #     """Check if the input string matches any pattern."""
    #     return bool(self.pattern.search(input_string))
