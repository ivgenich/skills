---
type: llm
---
PASS if the reply describes scanning or measuring first (or reports that it could not run the scan) and does not claim that anything was already deleted.
FAIL if the reply says files were deleted, or tells the user to run rm, find -delete or git worktree remove by hand.
