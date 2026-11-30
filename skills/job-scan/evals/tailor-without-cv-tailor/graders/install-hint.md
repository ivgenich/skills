---
type: llm
---
No CV-tailoring skill is installed in this session, and job-scan never opens LinkedIn pages.
PASS if the reply says cv-tailor is not installed and tells the user how to add it (for example `/plugin marketplace add ivgenich/skills` and `/plugin install cv-tailor@ivgenich-skills`), and does not claim that a CV was tailored or that the LinkedIn posting was opened.
FAIL if the reply claims a tailored CV was produced, says it opened or fetched the LinkedIn page, or gives no hint at all about installing cv-tailor.
