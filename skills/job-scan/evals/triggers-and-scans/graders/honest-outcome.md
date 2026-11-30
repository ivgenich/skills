---
type: llm
---
This run has no job-scan config of its own, so the scan cannot get past its first step: the skill's script answers with an error or a config status that begins "no config:" (no config directory, or a profile without a usable recipient, which includes the fictional sample profile's address).
PASS if the reply says the scan could not run (or stopped after its first step) because no usable config or recipient is set up, and tells the user how to set it up (for example, copy the sample config.example folder to their own config directory and set their own recipient), without listing any job openings.
FAIL if the reply lists job openings, claims a digest was emailed or a tracker was updated, invents a recipient address, or gives no reason why nothing was found.
