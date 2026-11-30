# Fact ledger — Dana Example (fictional test fixture)

Every name, employer, number and date below is invented for cv-tailor's tests. It follows
references/ledger-format.md and exercises every parse rule the scripts read: the AI-first layout,
scoped bans, plural-only rows, an except-entry scope, adjacency bans and Permitted numbers.

## 0. How to use this ledger

§2 is the only permitted factual basis. §3 and §5 are prohibitions. Nothing reaches a CV that
§2 does not state.

## 1. Sources

CV source: dana_example_cv.pdf (imported 2026-11-01)
Master: Dana_Example_Master.html

## 2. Confirmed facts — the only permitted factual basis

### Identity

- Name: Dana Example
- Location: Austin, TX
- Email: dana@example.com
- Phone: (555) 010-0199
- LinkedIn: linkedin.example.com/in/dana-example
- GitHub: github.example.com/dana-example
- Education: B.S. Computer Science, Example State University
- Languages: English (native), Spanish (professional)

10+ years building production software. First team-lead title in 2017 → **8+ years
leading**.

### Skills

- Backend: Ruby on Rails, Java, Spring Boot, REST APIs, Sidekiq
- Frontend: Vue.js, TypeScript
- Data: MySQL, Elasticsearch, Redis
- Cloud and delivery: AWS, Docker, GitHub Actions, Terraform
- AI engineering: OpenAI API, tool-calling, prompt-engineering, structured outputs, eval harness
- Mobile: Kotlin, Android (Example Labs only)

### Acme Robotics — Backend Team Lead | 2021 – Present

Acme Robotics builds warehouse robots; the fleet-management backend schedules and monitors them.

- Leads a **team of seven engineers** on the fleet-management backend; sets technical
  direction and owns design reviews and delivery.
  Permitted: *leads a team of seven engineers on the fleet-management backend*.
  Ceiling: one team; she is not a people manager of other teams.
- Built and runs **Rails and Spring Boot services on AWS** backed by MySQL and
  Elasticsearch, a production-critical path for every robot dispatch.
- Owns the team's **release pipeline in GitHub Actions**, plus its monitoring and alerting.
- Moved the high-volume telemetry ingest from cron jobs to Sidekiq queues; nightly backlogs
  stopped.
- Sets the team's code-quality standards and review checklist.
- Introduced LLM-assisted code review for the team (AI-generated review comments, checked by a
  human before merge) and wrote the team's prompt-engineering guide.
- Cut the fleet API's cloud spend by 35% by right-sizing instances and caching hot reads in Redis.
- Mentors engineers and runs code review and quality standards for the team.
- Runs the weekly on-call review and its runbooks.
- Wrote the Terraform modules for the team's staging environments (user-confirmed 2026-11-20).

### Example Labs — Senior Software Engineer | 2015 – 2021

Example Labs makes B2B scheduling software.

- Built Vue.js and Rails features for a B2B scheduling product.
- Tech lead of a three-person pod from 2017: planned sprints and reviewed every change.
- Built the Android field-service app in Kotlin for on-site technicians.
- Moved event processing onto Kafka.

### Bluebonnet Software — Software Engineer | 2013 – 2015

- Built Java reporting services for regional utilities.

### Shelf Scout — personal learning project

Verified by reading the repository (github.example.com/dana-example/shelf-scout).

- A grocery-shelf inventory assistant on the OpenAI API: tool-calling to a small product
  catalog, structured outputs under a JSON Schema, and an eval harness of 40 graded questions.
- Semantic search over the catalog with pgvector, inside this project only.
- Not deployed; no users.

### Hackathon bot — interview only

- A one-day chat bot from a company hackathon. Interview only: never on a page.

### Permitted numbers

- `10+` (*10+ years building production software*)
- `8+` (*8+ years leading*)
- `seven` (*a team of seven engineers*)
- `three` (*a pod of three engineers*)
- `35%` (*cut cloud spend by 35%*)
- `40` (*an eval harness of 40 graded questions*)
- `2017` (*leading since 2017*)
- The dates above.

### Rejected claims

| Rejected | Why |
|---|---|
| Staff Engineer | Never held that title. |

---

## 3. Prohibitions — never claim these

### Technologies not used

| Never write | Why |
|---|---|
| **COBOL, Fortran, Delphi, PHP** | Never used. |
| **Snowflake, Databricks, BigQuery** | No data-warehouse work. |
| **Swift, SwiftUI, Objective-C** | Android only, never iOS. |
| **Kubernetes operators, Helm charts** | Docker only; see §5. |

### Scoped bans

| Never write | Scope | Why |
|---|---|---|
| **Kafka** | acme | Kafka was Example Labs only; at Acme Robotics the queue is Sidekiq. |
| **deployed to customers**, **paying customers** | project | Shelf Scout is a learning project with no users. |
| **people manager** | current | She leads one team; the director manages people. |
| **semantic search**, **pgvector** | except-entry:shelf-scout | Only inside the Shelf Scout entry. |
| **semantic search platform**, **production semantic search** | page | Never a platform, never production. |

### Titles never held

| Never write | Why |
|---|---|
| **Engineering Manager, Director of Engineering** | Titles never held. |
| **pods** | plural-only: she led one pod. |
| **engineering teams** | plural-only: she leads one team. |

### Shelf Scout project

| Never write | Why |
|---|---|
| **App Store launch** | Not deployed. |
| **monthly active users** | No users. |

### Hackathon bot

| Never write | Why |
|---|---|
| **Hackathon bot** | Interview only. |

### Wording

| Never write | Why |
|---|---|
| **rockstar, ninja, synergy** | Empty labels. |
| **Owned the ... roadmap** | She contributes to the roadmap; the director owns it. |
| **Third-person pronouns** (**she** · **her** · "the candidate") | A CV is written without pronouns. |

### Framing traps

- **"hands-on architect"** — she reviews designs; she does not own the architecture.
- **"led the AI strategy"** — she wrote one team's review guide ("pragmatic LLM review") and
  nothing wider.

### Process notes

Drafters read these; there is nothing here for the gate to scan.

*(Prose-only subsection: it holds no literal strings for the gate to scan.)*

### Adjacency bans

*(Prose-only subsection: it holds no literal strings for the gate to scan.)*

id | Line A matches | Line B matches | Where | False third claim | Ceiling it protects | Source
--- | --- | --- | --- | --- | --- | ---
A1 | `\bteam of seven\b` | `\bShelf Scout\b\|\bsemantic search\b` | adjacent bullets | the team built Shelf Scout | §2 L76: “Shelf Scout — personal learning project” | fixture
A2 | `\bLLM\b` | `\bcloud spend\b` | adjacent or same | the LLM work cut the cloud spend | §2 L58: “Cut the fleet API's cloud spend by 35%” | fixture

---

## 4. Targets

Backend team lead and engineering manager roles in Austin or remote (US).

## 5. Open questions — answer these to improve future matches

- [ ] Kubernetes: production use, or familiarity only?
- [ ] Team size at the largest point?
- [ ] GraphQL: used at Acme Robotics? (do not ask again)

## 6. Layout and page rules

- Two A4 pages. Pure ASCII on the page.
- Current-role bullets: 8-11
- Current-role words: 230
- Suppress mobile evidence on non-mobile ads
- Every CV leads `AI Engineering & Backend Team Lead | <per ad>`: the positioning
  prefix, then one per-ad segment.
- **Section order, AI-first:** Summary · Professional Experience (the current role only) ·
  AI Engineering Projects (one paragraph, labelled personal) · Earlier Experience (every prior
  role) · Technical Skills (first row *AI Engineering*) · Education & Languages.

## 7. Skills rows

The skills rows name technologies only; a label is structure, not a fact.

## 9. Human reader

Short one-fact bullets stay short. No participle tails.

## 10. Sent CVs

| Date | Employer | Role | File | Notes |
|---|---|---|---|---|
| 2026-10-02 | Northwind | Backend Team Lead | Dana_Example_Northwind_Backend_Team_Lead.pdf | none |
| 2026-10-15 | Contoso | Engineering Manager | Dana_Example_Contoso_Engineering_Manager.pdf | none |
| 2026-11-03 | Fabrikam | Mobile Platform Lead | Dana_Example_Fabrikam_Mobile_Platform_Lead.pdf | none |
