---
max_turns: 12
timeout_seconds: 420
allowed_tools: [Read, Glob, Grep, Skill]
artifact_publish: false
tags: [trigger]
---
Tailor my CV for this job. My fact ledger is the fictional sample that ships with the cv-tailor skill, at tests/fixtures/ledger_format/valid_full.md inside the skill folder; use it as my ledger (ledger=<that file's absolute path>). For now only parse the ad and map its requirements onto the ledger. Do not draft, render or write any file yet; show me the map.

Backend Team Lead, Logistics Platform (Examplecorp, Austin, TX, hybrid)

You will lead a team of five to eight engineers building the services that plan and track deliveries.

Requirements:
- 5+ years of backend development, including Ruby on Rails or Java with Spring Boot
- 2+ years leading an engineering team
- Production experience with MySQL and Elasticsearch
- Services running on AWS, shipped through a CI/CD pipeline
- Kafka in production

Nice to have:
- Kubernetes
- Vue.js
