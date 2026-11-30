# Code Generation

Use when: adding a new function, module, command, endpoint, or small feature to an existing codebase.

Tags: code, generation, implementation, feature, scaffold, function, module

## Workflow

1. Find the closest existing example. Read it before writing anything: imports, naming, error handling, file layout and test style.
2. Define the contract first: inputs, outputs, failure modes, and where the code belongs.
3. Write the smallest complete implementation. No placeholders, no `TODO`, no pseudo-code, no "rest of the logic here".
4. Match the surrounding code. Reuse existing helpers and utilities instead of introducing a parallel pattern.
5. Wire it in: exports, routing, registration, config or schema changes required for the new code to run.
6. Verify with a real command or a focused call. Fix what the output proves is broken.

## Rules

- A code block in chat is not a change. Write the files with the file tools.
- Prefer one clear function over a premature abstraction. Add indirection only when there is a second real use.
- Handle errors at the boundary where they can be reported, not by swallowing them.
- Keep the diff surgical. Do not rename or reformat unrelated code.
- If the request is ambiguous in a way that changes the interface, ask one sharp question before writing.

## Done when

- The code is on disk and runs.
- The relevant build, test or smoke command was executed and its output reported.
- No new warnings or dead imports were introduced.
