# Session log

## Session 1: 2026-11-20 · Coupling & information hiding

- **Covered:** Parnas's assumptions model; the four coupling types; temporal
  coupling; JWT signed vs encrypted, decode vs verify (a prerequisite gap
  filled mid-session).
- **Bloom's level reached:** Apply (classified 4/4 unlabelled scenarios
  correctly, with sensible fixes). Evaluate is partial: explaining *why*
  separate DBs relied on the tooling symptom (Alembic clash), not the
  principle (private schema = freedom to change).
- **Struggled:** listing what canvas assumes about users (needed the model
  supplied); thought key rotation would break canvas and an algorithm change
  wouldn't (backwards); said bcrypt→argon2 would be noticed; thought a k8s
  rename was safe.
- **Confidence:** self-rated 8/10. Tutor estimate: 8 for spotting, ~7 for
  explaining. Slightly over-confident on explanation.

### Spaced review due (session 2)
- Name canvas's assumptions about users, and say which one is persisted as data and why that's worst
- Decode vs verify
- Why separate DBs: the principle, not the Alembic symptom
- Why content coupling is worse than common coupling (ownership hidden; rules skipped)

## Learning Records

### LR-0001: Background is monoliths. Repo is the anchor
Mostly monolith experience. Built `fastapi-microservices` (users issues
RS256 JWTs, canvas verifies them via JWKS; one DB per service). Teach every
concept through this repo first; it's also the source of "real experience" stories.

### LR-0002: JWT mechanics were a prerequisite gap. Now filled
Didn't know `sub`/`kid`, or signed vs encrypted, and said "decoded" for
"verified". After a direct explanation, the Feynman answer said "signature is
confirmed by the public key". Re-check decode vs verify in review.

### LR-0003: Misconception corrected: what canvas assumes about key/algorithm
Believed the key "never changes" and that changing the algorithm was safe. Corrected:
canvas assumes *a key in the set* (rotation-safe via `kid` refetch) and *pins*
RS256. Shows the core idea: a smaller assumption gives the other side more freedom.

### LR-0004: Can classify coupling types in new scenarios
Correctly labelled content/pass-through/domain/common in unlabelled repo
scenarios and proposed reasonable fixes (API instead of a DB write; a BFF to
skip the middle service). Next step: the *why* behind content coupling (it
skips the owner's state machine and its events). That leads into aggregates.
