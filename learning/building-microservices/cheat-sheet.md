# Cheat sheet

## The test for a boundary
Does a typical change land on **one side** of it? If yes, it's a good boundary.

## Coupling, loose → tight
| Type | Smell | Fix |
|---|---|---|
| Domain | A calls B's API | Fine. Watch the fan-out and temporal coupling (cache, async) |
| Pass-through | A sends data to B only for C | Skip B, let B build the data itself, or treat it as an opaque blob |
| Common | Shared DB/table | One owner. Others send requests to it |
| Content | Writing to another service's tables | Never. Go through its API |

## Rules from Ch 2
- "Connections between modules are the assumptions they make about each other" (Parnas)
- Strong cohesion + low coupling = a stable structure (Constantine's law)
- Cohesion = "code that changes together, stays together"
- A request to a service is something that service can **refuse**
- A thin CRUD wrapper over a DB is a sign of weak cohesion

## This repo
- canvas assumes about users: JWKS URL, `iss` string, RS256, `aud=canvas`, `kid` in the set, `sub` stable
- The silent killer: `sub` is stored in `Claim.owner`, so changing it orphans data with no error
- Separate DBs make crossing the boundary a deliberate act
