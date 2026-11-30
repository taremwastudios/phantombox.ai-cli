# Code Explanation

Use when: the user asks what a file, function, algorithm, error or architecture does.

Tags: explain, explanation, understand, architecture, algorithm, walkthrough, read

## Workflow

1. Read the real code first. Never reconstruct behavior from a filename or a stale summary.
2. Identify the entry point and follow the data as it moves. Stop when the question is answered.
3. Answer in this order: the one-sentence purpose, the mechanism, then the detail that matters.
4. Cite the lines that prove the answer as `path:line`. Quote only the lines needed.
5. Explain the reason behind a design when it is not obvious: the constraint, trade-off or historical decision.

## Rules

- Do not rewrite the code being explained. Explanation is not an edit request.
- If the user wants a change applied, show the smallest patch and say which mode applies it.
- Separate what the code does from what it was probably intended to do.
- If part of the answer is uncertain, name that part and the check that would settle it.
- No summary padding and no restating the question. Stop when the question is answered.

## Done when

- The user can point at the cited lines and understand why they behave that way.
