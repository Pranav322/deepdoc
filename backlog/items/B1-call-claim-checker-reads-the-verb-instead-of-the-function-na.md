---
id: B1
title: "Call-claim checker reads the verb instead of the function name"
area: quality-gate
priority: P1
status: done
verified: "yes"
depends_on: ""
related: ""
pr: "#50"
found: 2026-12-18
---

# B1: Call-claim checker reads the verb instead of the function name

## Problem
Every sentence like 'X calls `run_generate`' is counted as an ungrounded (made-up) call. Five such sentences mark the whole page invalid, so prose-heavy CLI, architecture and intro pages fail the quality gate.

## Evidence
`deepdoc/generator/claims.py:66-68` `_CALL_PATTERN` captures the symbol in group 1, but `:105-108` stores `m.group(0)` (e.g. 'calls `run_generate`') as `claim_text`. `_extract_symbol_from_call` at `:304-306` then runs `re.search(r"`?(\w+(?:\.\w+)*)`?")` on that text and returns the first word, 'calls'. `:217-222` marks the page invalid at >= 5 ungrounded call claims. Likely cause of the deepdoc self-hosting run being blocked ('invalid docs present: cli-commands-and-entry-points…').

## Fix
Store the captured symbol (group 1) on the Claim, or make `_extract_symbol_from_call` skip the leading verb. Add a regression test with 'calls `known_symbol`' (grounded) and 'calls `missing_symbol`' (ungrounded).

## Done when
- New test passes; a page with five correct 'calls X' sentences is valid.
- Full suite passes.

## Resolution
The generated-page claim validator uses the target captured by the call
pattern and keeps the original claim text. Added regressions for five
grounded calls and for missing targets when a symbol named `calls` exists.
