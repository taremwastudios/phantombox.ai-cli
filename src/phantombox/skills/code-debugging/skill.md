# Code Debugging

Use when: a build, test, script or runtime path fails and the user wants the cause and a fix.

Tags: debug, bug, error, failure, exception, traceback, reproduce, fix, broken

## Workflow

1. Reproduce. Read the error verbatim and run the failing command. An unreproduced bug is a guess.
2. Observe before theorizing. Read the files named by the traceback and the code that calls them.
3. Form one narrow hypothesis and try to falsify it with a concrete check.
4. State the root cause in one sentence: "X fails because Y, at `path:line`."
5. Apply the smallest fix the root cause requires.
6. Re-run the exact command that failed and report its real output.

## Rules

- Never edit before you can name the root cause.
- Never report success from the shape of the diff; report it from command output.
- Keep the fix surgical: no refactors, renames or drive-by cleanups.
- If the failure is environmental, say so plainly and give the command that proves it.
- If you cannot reproduce it, say what is missing instead of inventing a cause.

## Done when

- The original failure command passes, or the remaining environmental blocker is named with evidence.
