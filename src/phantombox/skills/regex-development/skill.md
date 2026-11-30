# Regex Development

Use when: creating, explaining or troubleshooting a regular expression.

Tags: regex, regexp, pattern, match, search, replace, validation, capture-group

## Workflow

1. Collect concrete examples that must match and concrete examples that must not.
2. Ask which regex flavor is in use: Python, JavaScript, PCRE, Go RE2, POSIX, and whether multiline or Unicode mode applies.
3. Build incrementally from the literal anchors, then add one group or quantifier at a time.
4. Prefer the weakest operator that works: literal before class, class before wildcard, lazy only when needed.
5. Test every positive and negative example in the real flavor before presenting the pattern.
6. If the pattern is used for validation, anchor it and state whether partial matches are acceptable.

## Rules

- Escape metacharacters in literals and stay aware of double-escaping in strings, JSON and shell.
- Avoid nested quantifiers such as `(a+)+` on untrusted input; they can backtrack catastrophically.
- Use named groups when the extraction intent is not obvious.
- Do not parse HTML, JSON or nested languages with regex when a parser exists.
- Show the test cases with the answer, not just the pattern.

## Done when

- The pattern matches all positive examples, rejects all negative examples, and the flavor and flags are stated.
