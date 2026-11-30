# API Development

Use when: designing or implementing HTTP/REST endpoints, request and response schemas, or client-facing contracts.

Tags: api, rest, http, endpoint, route, json, openapi, contract, status-code

## Workflow

1. Write the contract before the handler: resource, method, path, auth, inputs, outputs, status codes and errors.
2. Validate every input at the edge. Reject unknown or malformed data with a specific error body.
3. Reuse the project's existing routing, serialization, validation and error-response patterns.
4. Make list endpoints bounded and paginated by default. Never return an unbounded table scan.
5. Decide idempotency for retried writes and document it.
6. Return stable error shapes: code, message, and field details where applicable.
7. Test the success path, a validation failure, an auth failure and a not-found case.

## Rules

- Do not leak stack traces, SQL, internal paths or secrets in responses.
- Distinguish 400 (bad input), 401 (unauthenticated), 403 (not allowed), 404 (missing), 409 (conflict), 422 (semantic validation) and 500 (server fault).
- Keep transport concerns out of the business layer.
- Version or evolve the contract deliberately; do not silently change field meaning.
- Use parameterized queries and never interpolate user input into SQL or shell commands.

## Done when

- The endpoint works end-to-end, errors are shaped consistently, and tests cover the contract boundaries.
