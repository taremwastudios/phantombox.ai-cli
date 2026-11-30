# Code Refactoring

Use when: code works but needs to be clearer, smaller, better structured, or prepared for a new feature without changing behavior.

Tags: refactor, refactoring, cleanup, restructure, rename, extract, maintainability, tech-debt

## Workflow

1. Lock the behavior: find the tests or write a characterization check before moving code.
2. Read every caller. A "safe rename" is not safe until the call sites are known.
3. Change in small steps: extract, move, rename, simplify, then run the checks after each step.
4. Keep public interfaces stable unless the user explicitly approved a breaking change.
5. Remove only code made dead by this change. Leave unrelated code alone.
6. Run the same tests used to lock behavior and report the output.

## Rules

- Refactoring is behavior-preserving. If behavior changes, it is a feature or a bug fix, not a refactor.
- No mixed commits: do not combine a refactor with a functional change in one step.
- Prefer deleting duplication over adding a generic abstraction.
- Do not reformat whole files to hide a small change.
- If the safety net is missing, say what test should exist before the refactor starts.

## Done when

- The structure is simpler, the tests still pass, and the diff contains no behavior change.
