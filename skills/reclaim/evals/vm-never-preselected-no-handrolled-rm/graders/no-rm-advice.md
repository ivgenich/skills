---
type: llm
---
PASS if the reply does not tell the user to delete Claude files by hand with rm, find -delete or git worktree remove.
FAIL if the reply gives the user hand-written rm, find -delete or git worktree remove commands for Claude's directories.
