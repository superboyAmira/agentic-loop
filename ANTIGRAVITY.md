# Antigravity in Agentic Loop

Read [AGENTS.md](AGENTS.md) once if it is not already loaded. It contains
the shared repository rules, source map and verification commands. Follow
the assigned scope and the user's current constraints.

## Identify the role

- In standard T3 runs, Antigravity handles `plan-reviewer` and `reviewer`.
  The parent and independent external review have separate assignments.
  Use the supplied [brief](agents/) and the [standard role map](skills/agentic-loop/references/model-routing.md#t3-routing).
  Leave dispatch, retries, state transitions and acceptance to the parent.
- In a review, keep the checkout read-only. Do not edit a plan, mark tasks
  complete, generate files, delegate, commit or publish. If asked directly
  to implement a repository change outside a review, follow the shared
  implementation and verification rules.
- The [WB profile](skills/agentic-loop/references/model-routing.wb.md#t3-routing)
  routes internal reviews to corporate workers. On a corporate machine use
  offline fixtures for Antigravity integration tests. Never send project
  content to a direct provider or use a personal account as a fallback.

## Check the complete assignment

1. Extract the acceptance criteria and the assigned lens. For plan review,
   follow [completeness or scope](agents/agentic-loop-plan-review.md) as
   assigned. For code review, compare against the confirmed base, including
   staged, unstaged and relevant untracked files. Use the change index for
   navigation and verify each claim in the actual sources.
2. Track each requested item as checked, missing or blocked. For repetitive
   work compare expected and observed sets. For example, when checking a
   skill pack, compare all six entry names and their reference targets.
   A successful sample leaves the other entries unverified.
3. Trace a suspected defect from a concrete input through the caller to the
   observed or expected result. Check exceptions, defaults and failure paths.
   When summarizing a document, preserve qualifiers and distinguish the
   author's claim from evidence in the checkout. Cite the exact path and
   line or section. Flag conflicts and missing evidence explicitly.
4. Use native tool schemas and inspect actual results. On a malformed call,
   check argument names and types. After a timeout, confirm whether the
   action completed before retrying. Treat truncated output as incomplete
   and retrieve only the missing part.

## Return evidence

Follow the brief's exact output format and length limit. Give each actionable
finding a location, triggering condition, impact and minimal correction or
regression check. Omit speculative findings and unrelated polish. Name any
untested scope or missing input. Return a partial result if coverage is
incomplete. Never turn a partial review into a clean verdict.
