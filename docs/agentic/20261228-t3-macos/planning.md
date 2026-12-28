# Planning record • 2026-12-28

[Implementation plan](../../plans/20261228-t3-macos.md) · [Profile decisions](model-routing.md) · [Documentation checklist](needs-documenting.md)

## Intent and scope

Deliver a separate macOS setup for T3 Code that can reproduce the working corporate provider, install the six skills, and dispatch the twelve existing agent instructions across providers. This planning pass creates documentation only.

## Confirmed decisions

- macOS only. Include the application, required CLIs, provider configuration, authentication checks, skills and runtime.
- Keep the same Codex parent and independent reviewer in both profiles. Switch workers and internal review. The standard profile uses both Antigravity and OpenCode with OpenRouter.
- Required acceptance is the full six-skill WB cycle on this corporate Mac. Use `--company wb` for installation and upgrades. Skill invocations, diagnostics and resume use the selected profile. Use gateway-backed Codex for orchestration and independent review, and the internal WB proxy for workers.
- The standard profile still runs without AGC on unrestricted machines. Here, test it only with offline fixtures. No live standard provider calls or sign-in probes. Preserve existing provider settings and one target per role. Resume keeps the recorded selection.
- Keep the existing Claude installation and manual launch usable.

## Design and testing

A shared runtime and generated T3 entry points avoid maintaining six separate copies of the skill logic. T3 handles cross-provider delegation. Native command-line clients supply model access. Keep state, limits and verification in the existing Python scripts. Test with temporary homes, recorded capability fixtures and synthetic tasks before any live checks. The reference Mac has an existing corporate provider that must be adopted without duplicating credentials or changing unrelated settings.

## Open dependencies

For WB, establish a distribution source for the separate proxy and verify the AGC route before the first Codex turn. For standard T3, check option mapping against offline catalogs here. Live standard account availability is outside corporate acceptance.
