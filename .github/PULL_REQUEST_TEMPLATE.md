<!--
Solve one underlying problem per PR (split independent fixes or separable features).
Use a plain-language Conventional Commit title, e.g. "fix(restore): never replace files unasked during a restore".
HTML comments like this are hidden when GitHub renders the PR.
-->

## Problem

<!-- Explain the problem in a sentence or two. Include expected behavior and reproduction steps where relevant. -->

## Change

<!-- Explain how this fixes the problem. If it spans multiple areas, note why they belong in the same PR. -->

## Surfaces

<!-- Check every surface touched. For user-facing changes, note whether CLI, HTTP API, MCP, /llms.txt, and Web UI stay in sync (or why any was intentionally omitted). -->

- [ ] Core / CLI
- [ ] HTTP API / MCP / `/llms.txt` / `/metrics`
- [ ] Web UI (`blood/src/web_ui.blood`)
- [ ] Docs / CI / Build

## Verification

<!-- List exact commands and pass counts run for the changed behavior, and explicitly state anything you could NOT check ("Tests pass" alone is insufficient). For Web UI changes, upload before/after screenshots to GitHub — never commit PR-only assets. -->

- [ ] `bash blood/build.sh check`
- [ ] `bash blood/build.sh test`
- [ ] Relevant `blood/drill/` suite(s) run (list which below)
- [ ] If embedded JS in `blood/src/web_ui.blood` changed, verified with `node --check`

## Notes

<!-- Behavior changes, upgrade caveats, known limits, or trade-offs to know about. Delete this section if unused. -->
