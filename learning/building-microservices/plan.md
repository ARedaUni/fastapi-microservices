# Building Microservices (Newman, 2nd ed.) — Chapters 2 & 3

## Mission

Understand microservice boundary trade-offs well enough to explain and defend
real design decisions in `fastapi-microservices` (users + canvas) out loud, in
interviews and design reviews: from my own code and its failure modes, not by
quoting the book.

## Learner

- Background: mostly monoliths. Built this repo's two services.
- Goal: intuitive grasp of trade-offs, explained from real experience.
- Preference: concrete first, using the repo as the running example.
- Preference: short readings pointed at *during* each lesson step (book pages,
  articles) for input from several sources. Don't save them all for the end.
- Source: the PDF, moved to `~/Building Microservices ... Sam Newman.pdf` (macOS
  blocks reading from Downloads). Ch 2 = PDF pp. 57–100, Ch 3 = pp. 101–120.

## Sessions

- [x] **1. Coupling & information hiding** (Ch 2, first half): a boundary is
  good when most changes land on one side. Parnas's "connections are
  assumptions". The four coupling types. Repo: how canvas trusts users (JWT/JWKS).
- [ ] **2. Aggregates & bounded contexts** (Ch 2, second half): `Claim` as an
  aggregate and its state machine; "a request can be refused"; `owner` as an
  implicit cross-service reference (CustID vs URI, Fig 2-13); bounded contexts,
  hidden vs shared models; event storming; volatility, data, technology and
  organisation as other ways to split.
- [ ] **3. Splitting the monolith** (Ch 3): have a goal; incremental migration;
  premature decomposition (Snap CI); what to split first; code-first vs
  data-first; strangler fig, parallel run, feature toggle; the costs of splitting
  the data (joins, integrity, transactions); the reporting database. Repo: what
  it would cost if users and canvas were one app.

See [resources.md](./resources.md) · [session-log.md](./session-log.md)
