# Glossary

Terms the learner has demonstrated, not just heard.

- **Coupling (Parnas)**: the assumptions one module makes about another. Fewer
  assumptions leave the other side freer to change.
- **Domain coupling**: one service uses another's functionality (canvas → users
  for keys). Loose and unavoidable. Many downstream calls are a warning sign.
- **Pass-through coupling**: a service carries data only because a service
  further along needs it. A downstream format change ripples back up the chain.
  (Page-Jones's term: "tramp coupling".)
- **Common coupling**: two services read or write the same data (a shared DB).
  The schema becomes an unspoken contract.
- **Content coupling**: one service changes another's internal state directly
  (writes to its tables), going around that service's rules. Avoid it.
- **Signature verification**: checking a JWT's signature against the
  issuer's public key. That is what makes a token trustworthy. Decoding only
  reads it, and anyone can decode a token.
