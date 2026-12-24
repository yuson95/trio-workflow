# Project rules · {{project}}

Generic process, parallel and limit rules live in the trio-workflow skill (`builder.md`). Only project-specific rules belong here; they win over the skill when the two conflict.

1. **Roles**: Reviewer = {{reviewer}}; Builder = {{builder}}; same model family: {{same_family}}.
   - Review handoff: the operator relays <or: automatic — the builder starts the reviewer session, the reviewer sends the result back; how: …>.
   - Inner layer: built-in (or `pstack`, installed in <tools>).
   - Skill: {{skill_dir}}. If your tool's skill list does not show it, read `SKILL.md` and `builder.md` there.
2. **Baseline and branches**: a new worktree on a short path outside the repo and a local branch from current `main`; integration branch `wip/<plan>`; remote policy: <main plus release branches>.
   - Delivery: {{delivery}}. In `pr` mode: forge, CI tiers per PR, standing authorization for the builder and the reviewer.
3. **Checks**: quick command <…>; full command <…> and its duration; report summary lines only; a missing environment is `NOT_RUN`.
   - Heavy-check lock: `{{lock}}`. How it is used: `builder.md` step 5.
   - Heavy-run environment: required <NAME=value, …>; forbidden <NAME, …>; rules file for `TRIO_HEAVY_ENV`: <path>. Quick checks while a heavy run is on: <reduced parallelism, or wait>.
   - Combining candidates that merge together for one pre-merge full check (`review.md` check tiers): manifests merged entry by entry `--entries <path:key>`; regenerated files `--generated <path>` with `--after "<command>"`.
   - Acceptance checks at the final stop, beyond the full check: <regression gate, recomputation, first-save replay, release build, screenshot matrix>.
4. **Verification recipe**: path to Launch / Doctor / Drive / Evidence / Cleanup and the feature map: <…>.
5. **Data and isolation**: data root <…>; isolated instance command <own port, own projects folder>; the operator's service: {{service}} (never touch it); secrets: <where they live, how checks read them>; production systems: <none / read-only>.
6. **Parallel**: worker cap 3; hotspot files: <…>.
   - Worker limits: the defaults in `builder.md` Limits for the builder tool <name>; overrides: none <or values, and why>. When the builder tool changes, check this line.
   - Usage (`builder.md` Limits, Usage): defaults; reserve band (one worker below `--reduce-below`): none <or a percent, and why>.
7. **UI conventions document**: <path>.
8. **Project-specific rules**: formatting, provenance, path rules, guard tests.
9. **Known issues**.
