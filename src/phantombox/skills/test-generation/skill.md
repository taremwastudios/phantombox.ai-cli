# Test Generation

Use when: writing unit, integration or functional tests for new or existing code.

Tags: tests, testing, unit-test, integration, pytest, jest, coverage, regression, fixtures

## Workflow

1. Read the public surface and the existing test style. Match the framework, naming and fixtures already in the repo.
2. List the contract: valid inputs, boundaries, invalid inputs, state transitions and failure modes.
3. Choose the smallest set that would catch a real regression. Cover behavior, not implementation details.
4. Write each test with a clear arrangement, one action, and precise assertions.
5. Make tests deterministic: no real network, no sleeping for timing, no dependence on test order, no shared mutable state.
6. Run the tests, then run the relevant existing suite to check for interference.

## Rules

- Assert observable outcomes, not private helpers.
- One reason to fail per test; use parameterization for input tables.
- Prefer a real object over a mock. Mock only at process, network or clock boundaries.
- Never weaken an assertion to make a failing test pass.
- When fixing a bug, add the regression test that fails before the fix and passes after.

## Done when

- The new tests pass, the existing suite still passes, and the output is reported.
