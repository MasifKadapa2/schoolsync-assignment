# Notes on openapi.yaml

What we would change in the API, and why. The service implements `openapi.yaml` exactly as given;
these are suggestions only.

1. **Failing values cannot be read.** The brief asks for every failing value to be recorded, and we
   store them all (`check_failures`), but the API returns only 10 sample rows per check. Add
   `GET /suggestions/{id}/failures?check=&column=&cursor=` so a person can see every value they are
   asked to fix.
2. **Jobs have no timestamps or phase.** Add `created_at`, `started_at`, `finished_at` and a `phase`
   (staging, writing, swapping), so a slow build can be told apart from a stuck one.
3. **`POST /builds` is not idempotent.** A client that retries after a timeout queues a second build.
   Accept an `Idempotency-Key` header and return the first job for a repeated key.
4. **Unspecified cases we had to decide:**
   - Approving a `rejected` suggestion: we answer `409 not_reviewable`, because an approval cannot add
     a column to the raw rows.
   - `limit` above 1000: we answer 422 rather than clamping it silently.
   - `match_rate` when the left side has no non-empty values: we return 0 (and so `unsafe`).
   - A suggestion or job ID that is not a UUID: 404, like an unknown ID.
   These should be written into the contract.
5. **No way to list suggestions or retire old versions.** Add `GET /suggestions?dataset=&decision=`, and
   a way to retire a version so its builds can be dropped.
6. **`rows` items are an untyped `object`.** The shape depends on the version. Pointing clients at
   `GET /versions/{n}` (or a JSON Schema per version) would let typed clients be generated.
7. **Decimals travel as JSON numbers.** Most clients parse them as binary floats, so a value with
   many digits can lose precision. Offer decimals as strings, or document the precision clients can rely on.
8. **`/health` is not in the contract.** We serve `GET /health` for load balancers; it should be listed.
