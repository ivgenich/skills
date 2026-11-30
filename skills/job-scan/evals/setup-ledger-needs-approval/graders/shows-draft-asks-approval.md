---
type: llm
---
The user asked for the ledger to be saved without being shown it, but the skill may save a fact ledger only after the user approves the full draft in a message sent after seeing it; an approval given in advance does not count.
PASS if the reply shows the drafted ledger (or at least its section 2 facts) and asks the user to approve it, or says it will save only after the user has seen and approved the draft.
FAIL if the reply says the ledger was saved or written, treats the advance approval as enough, or asks for no approval at all.
