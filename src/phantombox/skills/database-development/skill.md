# Database Development

Use when: creating schemas, queries, migrations, indexes, relationships or persistence code.

Tags: database, sql, schema, migration, query, index, transaction, sqlite, postgres, orm

## Workflow

1. Model the entities and relationships first: keys, cardinality, nullability, defaults and uniqueness.
2. Add constraints in the database, not only in application code.
3. Write the migration forward and backward where the tool supports it. Existing rows must remain valid.
4. Add indexes for the real access paths, not for every column.
5. Use transactions for multi-step writes and make retries safe.
6. Parameterize every query. Never build SQL with string formatting.
7. Test with realistic data, including empty results, duplicates and concurrent writes where relevant.

## Rules

- Do not store secrets or derived values that can drift from their source.
- Avoid N+1 queries; batch or join when the access pattern is known.
- Do not lock a large table for a migration when an online or batched path exists.
- Treat destructive changes as a two-step migration: expand, backfill, then contract.
- Keep timestamps and identifiers consistent with the project's existing conventions.

## Done when

- The schema enforces its invariants, the migration is reversible, and the query plan matches the access pattern.
