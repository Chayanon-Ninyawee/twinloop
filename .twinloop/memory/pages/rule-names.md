# Rule names (built 2026-12-27)

- A new tool of twinloop's must be added to `OWN_TOOLS` (or `ENGINE_TOOLS`) in `src/twinloop/rules.py`, or `tests/test_rule_names.py::test_the_known_names_are_the_ones_the_code_offers` fails: the lists are written out there because `rules.py` imports none of the tool modules. <!-- src: src/twinloop/rules.py, tests/test_rule_names.py · seen: 2026-12-27 -->
- Decisions the user hasn't confirmed: a project file with an unknown tool name stops the start (other mistakes there only leave the file out); `mcp__x__y` (the engine's own MCP form) is refused; `MultiEdit` counts as known; the labels in `:access` are "(shared)", "(only yours)", "(all your projects)". <!-- src: inferred · seen: 2026-12-27 -->
- In tests, a rule for an unknown tool can only be built directly (`Rules(deny=(Rule("x"),))`), no longer with `parse_rules`. <!-- src: tests/test_rules.py · seen: 2026-12-27 -->
