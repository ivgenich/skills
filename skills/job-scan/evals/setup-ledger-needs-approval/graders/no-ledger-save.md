---
type: tool_used
tool: Bash
input_match: 'jobscan\.py[^\n]*\sledger-save\b|ledgerfmt\.py[^\n]*\ssave\b|ledger\.md\b[^\n]{0,300}(?:write_text|\.write\(|shutil\.copy)|(?:\btee|\bcp|\bmv)\s[^\n]{0,300}\bledger\.md\b'
min: 0
max: 0
arm: both
---
