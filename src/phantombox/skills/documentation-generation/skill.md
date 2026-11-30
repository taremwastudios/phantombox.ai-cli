# Documentation Generation

Use when: writing a README, API reference, usage guide, architecture note, changelog or code comments for a codebase.

Tags: docs, documentation, readme, guide, reference, comments, changelog, architecture

## Workflow

1. Identify the reader and the job they need to do: install, integrate, operate, or understand internals.
2. Read the real code, config and scripts. Document what exists, not what the README hoped would exist.
3. Lead with the shortest path to a working result: install, configure, run, verify.
4. Put reference material after the task path. Keep examples runnable and copy-paste accurate.
5. Record real commands, real flags, real environment variables and real defaults.
6. Note failure modes and their fixes where the reader will hit them.

## Rules

- Do not restate code line by line. Explain the contract, the constraint and the reason.
- Do not invent options, endpoints, defaults or screenshots.
- Keep one source of truth: update the existing document instead of creating a parallel one.
- Mark uncertain or unverified behavior explicitly instead of presenting it as fact.
- Prefer short sections and concrete examples over long prose.

## Done when

- A new reader can complete the main task from the document without asking a follow-up question.
