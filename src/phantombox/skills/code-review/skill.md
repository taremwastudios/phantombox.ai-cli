# Code Review

Use when: the user asks for a review of code, a diff, a pull request, or a plan before it is built.

Tags: review, audit, critique, pull-request, diff, quality, security, best-practices

## Severity scale

- BLOCKER: data loss, corruption, security hole, crash, or an unrecoverable wrong result.
- MAJOR: wrong behavior, broken edge case, race, leak, or a design that cannot meet the requirement.
- MINOR: a smell that will cost maintenance time.
- NIT: naming, formatting, or preference. Mention at most a few.

## Workflow

1. Read the change and its callers. Reviewing a diff without context produces false findings.
2. Check the failure paths first: errors, empty input, permissions, cancellation, concurrency, and retries.
3. Order findings by severity, not by file order. Lead with the worst thing.
4. For each finding give: severity, the problem, why it matters in practice, and the concrete fix.
5. Cite every finding as `path:line`.
6. Spend one or two lines on what is done well and should not be touched.

## Rules

- Report only what you can point at in the code or plan. No speculative findings.
- Do not flood the review with nits. One blocker is worth more than ten style notes.
- Do not rewrite the code while reviewing. Suggested fixes are patches.
- If nothing is wrong, say so in one line. Never manufacture findings to look useful.

## Done when

- Every finding is actionable, cited, and ordered by what will actually bite in production.
