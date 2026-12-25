# Lead router

A lead comes in. The router finds the account it belongs to and picks the owner or the territory queue. It is a dry run by default. No lead gets an owner until a person says so: `--approve` in the offline run, `--apply` in Salesforce. Every decision goes in a log with the rule that fired. It routes Leads in Salesforce through the Salesforce CLI, and it runs offline on the data in this repo.

More than 240 tests. Python, DuckDB, SQL, the Salesforce CLI and an MCP server.

## Try it

Needs [uv](https://docs.astral.sh/uv/), which fetches the right Python itself.

```
uv sync
uv run pytest
uv run python -m revenue_engine.demo data/inbound/lead_002.json --renew
```

The last command runs a messy lead: no domain, and the company typed as "Hine Metric Co". Two accounts tie at 85.7. The router takes a fallback pick, writes in the log that it was a fallback, and assigns nobody. `--renew` asks for a new proposal, because the repo comes with one already waiting. Then approve it and read the log:

```
uv run python -m revenue_engine.demo data/inbound/lead_002.json --approve
tail -9 runs/audit.jsonl
```

With pip: `pip install -e . pytest && pytest`.

## What is in here

| Part | Where |
|---|---|
| Matching: exact domain, then fuzzy name, with a middle band for doubtful matches | `src/revenue_engine/matching.py` |
| Routing: territory, round robin that skips people who are out, response deadlines | `src/revenue_engine/routing.py` |
| Salesforce: reads Leads and Accounts, sets the owner, writes the rule and the reason back. A dry run unless you add `--apply` | `src/revenue_engine/salesforce.py`, `salesforce/force-app` |
| Data layer: accounts, contacts, activities and opportunities in DuckDB | `src/revenue_engine/warehouse.py` |
| MCP server: three read tools, so an agent sees the same data the router uses | `src/revenue_engine/mcp_server.py` |
| Scoring: a propensity model with a leakage guard | `src/revenue_engine/model.py`, `models/model_card.md` |
| Approval and audit: offline proposals wait for a person, and every step is logged | `src/revenue_engine/pipeline.py`, `runs/audit.jsonl` |

## Rebuild the data and the model

Both ship in the repo, so this is optional. The result is the same every time (seed 42):

```
uv run python -m revenue_engine.warehouse --rebuild
uv run python -m revenue_engine.model --train
```

### The lead book

`data/inbound/` holds two kinds of lead. `lead_001..003` are written by hand,
one per matching path: a clean domain match that routes around a rep on
vacation, a messy company name that goes ambiguous and falls through to the
tie-break, and one that matches nothing, so the router proposes a new account.

`lead_g*.json` are generated, so the routing surfaces have a real book behind
them — seven reps with load instead of two, four territories that all light up,
and an audit log whose rows differ from one another:

```
uv run python -m revenue_engine.leadgen --generate 40 --run
```

To start again from a clean history, use one command. The audit log is
append-only, so this archives the old log (never deletes it) and replays the
book once, ending with the three hand-written leads:

```
uv run python -m revenue_engine.leadgen --reset-demo
```

The log that ships with the repo is from August 9, before the name rule below got
stricter. One lead in it (L-2021) shows the older result, and three that match nothing
show a slightly lower score. `--reset-demo` writes a new log.

This fabricates **inputs only**, exactly as `warehouse --rebuild` already does
for accounts and activities. Every score, assignment and audit record is still
produced by running the real pipeline over those leads. The generator also
re-checks each lead against the real matcher before keeping it, so the path mix
it reports is measured rather than assumed. `--clean` removes the generated
batch without touching the three hand-written leads. Run `--generate 40` again
before the next `--reset-demo`, because a removed batch cannot be replayed.

Flags: `--approve` applies the proposed assignment, `--reject` sends it to human review, `--renew` replaces a proposal that is still waiting, `--fresh` resets round-robin rotation state (never the audit log), `--llm` enables the two LLM judgment steps. The LLM path needs both `ANTHROPIC_API_KEY` and the `anthropic` package, installed via the optional extra:

```
uv run --extra llm python -m revenue_engine.demo data/inbound/lead_001.json --llm
```

Without the key or the package every step uses its deterministic fallback and nothing touches the network. A missing package is reported distinctly (`llm_unavailable: anthropic not installed (install extra: llm)`) on stderr and in the audit trail, so it is never mistaken for an API failure.

A pending run persists its proposal to `runs/pending/<lead_id>.json`. A later `--approve` or `--reject` consumes that stored proposal exactly as it was shown, without re-running the pipeline or advancing the round-robin rotation a second time. The disposition is then recorded to `runs/resolved/<lead_id>.json`, so repeating the same `--approve` replays the recorded outcome instead of re-running anything. Only a proposal that was shown can be approved: `--approve` on a lead that has none is refused and logged (`approval_refused`). A corrupt pending file fails closed: the discard is audited (`pending_discarded`) and the run stops with instructions to regenerate a fresh proposal, so an unseen proposal can never be auto-applied.

## Three leads to try

1. **A clean lead.** `uv run python -m revenue_engine.demo data/inbound/lead_001.json --fresh --renew`

   The domain matches exactly (score 100). The account scores 0.9727, so the lead is P1 with a 15 minute deadline. The first EMEA rep is on vacation. The log shows a `routing_skip` record, then the assignment lands on the next rep.

2. **A messy lead.** `uv run python -m revenue_engine.demo data/inbound/lead_002.json --renew`

   Hivemetric and Pinemetric tie at 85.7. With `--llm` a model breaks the tie, and it can only answer with a name from the candidate list. Without it a fixed rule decides, and the log says `fallback_used`. The account scores 0.0017, so the lead is P2 with a 4 hour deadline.

3. **An unknown company.** `uv run python -m revenue_engine.demo data/inbound/lead_003.json`

   Nothing matches, so the router returns a `create_account` proposal instead of guessing.

A matched lead stops at `pending_approval` and its proposal is saved in `runs/pending/`. An unknown company stops earlier, at `new_account`. `--approve` applies the saved proposal exactly as shown. It does not run the pipeline again, and the round robin does not move a second time. Each log record holds the time, the stage, a SHA-256 hash of the inputs, the decision and the rule.

**Names.** A name that is only part of the other one ("Delta" and "Delta Dental", "Morgan Stanley UK" and "Morgan Stanley") is held at 89, just under the line for a sure match, so a person always looks at it. A space or a company form does not lose the match: "Pine Metric" finds Pinemetric, and "Meterhouse GmbH" finds Meterhouse. Two different forms, such as "Meterhouse GmbH" and "Meterhouse Inc", are two companies, so a person decides.

**The console** shows the same pipeline in a browser. Run `uv run python -m revenue_engine.ui`, then open http://127.0.0.1:5210.

**The MCP server** offers `lookup_account`, `account_context` and `territory_rules`:

```
uv run python -c "from revenue_engine.mcp_server import lookup_account; print(lookup_account('Hine Metric Co'))"
```

It uses the same scoring code as the matcher. Paths start from the installed package, so the server runs from any folder. Set `REVENUE_ENGINE_ROOT` to point it at another copy of the data.

## Salesforce adapter

The same matching and territory rules, run against real Leads in a Salesforce org through the Salesforce CLI. Added 2026-11-16 against a Developer Edition org with made-up records.

```
uv run python -m revenue_engine.salesforce            # dry run: prints proposals, writes nothing
uv run python -m revenue_engine.salesforce --apply    # writes to the org
uv run python -m revenue_engine.salesforce --lead <LeadId> --apply
```

- **Where it gets its information:** unconverted Leads, Accounts, active users and the `Relay_*` queues, read with SOQL through `sf data query`. Org alias `robi-dev`, or set `RELAY_SF_ORG`.
- **What it writes on the Lead:** `OwnerId`, `Matched_Account__c` (a lookup to Account, because a standard Lead has no link to one), `Routing_Rule__c` (which rule set the owner), `Routing_Note__c` (the match detail and the reason) and `Routing_SLA_Due__c`.
- **What a person still checks:** doubtful matches, leads in the consent hold queue, late leads, and anything with `fallback_used`. That flag is also on every lead it routes from a country it does not know, and the Routing Note says the territory is a guess.
- **Audit:** `sf_match`, `sf_route`, `sf_write` and `sf_sla` records in `runs/audit.jsonl`. A second `--apply` writes nothing (`no_change`) for a lead the router already gave to a rep. A lead still waiting in a queue is decided again, so it moves when a rep has room or already has the same person's other lead. If Salesforce refuses one write, the log says `write_failed` and the run goes on with the next lead.
- **Org setup:** `salesforce/force-app` holds five Lead fields, five queues, a list view and a permission set. Deploy with `sf project deploy start --source-dir force-app -o <org>` from `salesforce/`, then `sf org assign permset --name Relay_Routing -o <org>`.

Rules, in the order they run. The thresholds, tiebreakers, consent regions, working hours, lead cap and deadlines live in `config/routing.json`, so they change without a code change. The list of countries is in `src/revenue_engine/config.py`.

| Step | Rule | Routing Rule value |
|---|---|---|
| Consent | A lead from a consent region (EMEA by default) or from an unknown country, with `Consent_Given__c` unticked, goes to a hold queue. Consent is checked before the router first hands the lead to a rep. Unticking it later does not take the lead back. | `consent_hold` |
| Duplicate lead | A lead whose email already belongs to a lead a rep owns goes to that same rep. | `duplicate_lead_same_owner` |
| Match | Existing Contact email, then exact domain, then fuzzy name. Free-mail domains and shared sites such as facebook.com are ignored. | (in Routing Note) |
| Duplicate accounts | Several accounts for the same company are resolved by ordered tiebreakers: open opportunity, customer, latest activity, oldest account. | (in Routing Note) |
| Doubtful match | Two companies tied, two legal forms on one website, a score between 70 and 90, or only part of the name. Never guessed. The lead waits in the queue for a person, with the candidates listed, even when a rep is free. | `ambiguous_match_to_queue` |
| Owner | The matched account's owner. If that user is inactive, the first active owner up the parent chain. `hierarchy.mode: ultimate_parent` sends everything to the top of the hierarchy instead. | `account_owner`, `customer_account_owner`, `parent_account_owner`, `ultimate_parent_owner` |
| Queue | No account owner: the territory queue. | `territory_queue` |
| Assign | Inside a queue: the least-loaded member who is active, inside working hours and under the open-lead cap. Otherwise the lead waits in the queue and the note says why. | `round_robin_least_loaded` |
| SLA | Due time: 15 minutes for a customer or an account with an open opportunity, 60 for any other match, 240 otherwise. The clock starts when the lead is created, or when consent arrives, and it only runs in working hours. If that time has already passed when the router gives the lead to a rep, the clock starts again, so nobody gets a lead that is late. | `Routing_SLA_Due__c` |

A lead owned by a rep in one of the territory queues, or one this router already gave to a rep, is settled: a run does not move it (`--reroute` overrides). Consent still comes first for a lead the router has not seen before. Leads waiting in a queue are re-decided every run, so they drain to reps when hours open or consent arrives. Two kinds stay for a person: doubtful matches, and leads taken back from a rep after a missed deadline. The deadline check only takes back a lead the router gave out. A lead that the router left in a queue, and that a rep takes or a person hands out, stays with that rep. A lead that a person moves from one rep to another, directly or through a queue, keeps its old deadline, so the check can still take it back.

```
uv run python -m revenue_engine.salesforce --sla           # unworked leads past their due time
uv run python -m revenue_engine.salesforce --sla --apply   # send a rep's breached lead back to the queue
uv run python -m revenue_engine.salesforce --bench 5000    # time matching + routing, no org needed
```

Measured 2026-12-24 on a 2021 MacBook Pro: 5,000 generated leads against 2,000 accounts in about 7 seconds, matching and routing only, no org calls.

Limits:

- Tested in a dev org with 7 made-up leads and one real user. Round robin, the open-lead cap, working hours, deadlines, parent-chain owners and duplicate leads are covered by unit tests, not shown in the org, because the queues have no members.
- `--apply` decides again on the org as it is at that moment, so a lead can go to a different rep than in an earlier dry run. The log records each write, not who ran it.
- It reads every unconverted lead, closed ones included, and does not look at Status. On an org with working leads, start with `--lead`.
- Two names that differ by one short word can still score above 90: "Delta Dental of Ohio" matches "Delta Dental of Iowa" at 90 when Ohio has no account. Raise `auto_threshold` in `config/routing.json` for a list with many sister companies.
- A late lead goes back to the queue, and a person decides who gets it. It keeps its old due time then, so the report still shows it as late. Sending it straight to a different rep needs a new field for the last owner.
- Writes go one record at a time through the CLI. Fine for a demo; a production version would use the Bulk API.
- No propensity scoring in the org (the model's features live in the demo warehouse), no lead conversion, no buying groups or partner routing.
- When a rep leaves the company, the lead stays with that rep until a person moves it, someone runs `--reroute`, or the deadline check takes it back. When consent is withdrawn after a rep got the lead, it stays until a person moves it or someone runs `--reroute`.
- `--sla` leaves out a lead while its consent is missing or withdrawn. When consent comes back for a lead that a rep already has, the old due time still counts. A lead that a person takes from the consent hold queue by hand gets no deadline.
- A lead that found no queue (`no_queue_configured`) is decided again on every run until it has an owner or a queue, even if a person gave it to someone who works none of the territory queues.
- The router never empties a field. If a match becomes doubtful later, `Matched_Account__c` still shows the earlier account until a person changes it.
- Consent is one checkbox. Real consent rules differ by country and by channel.
- Salesforce's own duplicate rule blocks creating a Lead whose email matches an existing Contact, so the Contact-email match path could not be shown in this org.

## Architecture

```
data/inbound/*.json                    inbound signal
        |
match (rapidfuzz, 3-band policy) --> tie_break (LLM or fallback)
        |
enrich (DuckDB star schema: accounts, contacts, activities, opportunities)
        |
intent_summary (LLM or keyword fallback)
        |
score (logistic regression, features as of the demo clock)
        |
route (territory map -> availability-aware round-robin -> SLA tier)
        |
HITL gate --> approve / reject             every stage: runs/audit.jsonl
```

**The frozen demo clock.** The seed data never moves, so scoring against the real wall clock would decay toward zero as the calendar drifts past the last recorded activity. Instead, "now" is anchored to the dataset itself (the creation moment of the newest opportunity, plus one hour), so scores stay meaningful on any demo day and every run is replayable. The same as-of feature code path serves training and live scoring, which makes train/serve skew structurally impossible.

**The model.** Logistic regression on six as-of features, holdout AUC 0.8272 on the synthetic data. Full details, including the leakage guard and known limitations, are in [`models/model_card.md`](models/model_card.md).

**LLM guardrails.** The two judgment steps are the only places an LLM can participate, and it can never expand its own action space: a tie-break answer outside the candidate list, a malformed intent reply, an error, or a timeout all collapse to the deterministic fallback, and the audit record marks which path ran.

## Limits

The data is synthetic and small (40 accounts, 80 opportunities), so the 0.8272 AUC measures the injected signal, not real-world predictive power. The account behind `lead_001` has a planted burst of recent activity, so one sample lead scores high and one scores low. The matcher handles domains and fuzzy names but not subsidiaries, mergers, or free-mail domains. Routing covers four territories with two reps each; real territory management has capacity weighting, holdouts, and account ownership rules. The offline approval gate has a command line flag and a local console, with no sign-in. The audit log is append-only by construction but not tamper-evident beyond per-record input hashes (no chained hashes or signatures).
