# Research Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn any trigger into a finished lead: the company, its Bay Area headcount, its work style, the right person, a verified email and a draft waiting in Slack.

**Architecture:** One Apify client runs every LinkedIn and verification call, with caching and spending caps. New trigger feeds join the radar from plan 2. Research runs cheapest source first and stops as soon as a company is ruled out. Finished leads enter the workflow from plan 1. In proof mode this runs on real companies as research only, and cannot email them.

**Tech Stack:** Same as plans 1 and 2, plus Apify's REST API over httpx.

**Spec:** `docs/design.md`, sections "Trigger engine", "How it runs", "Agents" and "Stack".

## Global Constraints

- Requires plans 1 and 2.
- Real people found here are never added to `ALLOWED_RECIPIENTS`. In proof mode their drafts are marked "Research only" and have no Approve button.
- Every Apify run passes `maxTotalChargeUsd`. Caps: $1 a run, $3 a day, $60 a month. At the cap, stop and alert.
- Company data is cached 30 days, people 14 days, verified emails 30 days.
- LinkedIn calls run only for companies that already have a trigger, except the scheduled searches in Task 2.
- Qualified means 25 or more in-office in the Bay Area, or 40 or more hybrid. Unknown means "confirm on the call", never a guess.
- Contact order: office or workplace manager, operations, facilities, executive assistant, people team.
- Go wide first, deep when earned. A standard company starts with one person; if email 2 gets no reply within 2 business days, a second person in a different role is added. A top company starts with 2 or 3. Never more than 3 at once, never two in the same role, at most one from the people team.
- **Size cap for cold outreach.** Cold outreach starts only at companies with at most `company.max_bay_area_employees` Bay Area employees (250 in the profile). Exactly 250 is allowed. Over the cap is `too_large_for_outbound`: research stops after the size check, so no contact search, no email lookup and no cold email. A company named in `company.too_obvious` is `too_large_for_outbound` without any lookup. Both values live in `companies/<slug>.yaml`, never in code.
- **The cap never applies to people who come to us.** Replies, inbound forms, website visitors, referrals and leads a rep adds by hand go to a person at any size. If someone at a company over the cap publicly asks for a vendor, flag it for a person and send no email.
- Top means 60 or more in the office in the Bay Area, or a confirmed move-in within 90 days, or two or more recent signals. Everyone else is standard.
- No verified address, no email. Only the result `ok` may be emailed.
- A job post for an office manager only raises the score. It never starts outreach alone and is never mentioned: the person reading may be the one being replaced.
- The writer gets a `sayable_fact`, not the raw record. Never mention permits, costs, floors, headcount, LinkedIn or how long someone has worked there. Mention a move only when the company or the press has made it public; otherwise use a neutral opener.
- Funding and Glassdoor only affect ranking. Glassdoor is never mentioned to a prospect.
- Before real outreach, John approves the use of scraped LinkedIn data in writing.

## Review Focus

1. A company with 5,000 people worldwide and 8 in the Bay Area is not qualified. (Task 3)
2. Two companies share a name: a match without a matching website is held for a human. (Task 3)
3. The contact left the company last month: a stale profile is not used. (Task 4)
4. A catch-all or unknown address becomes a call task, not an email. (Task 4)
5. A loop or retry burns money: the daily cap stops it. (Task 1)
6. A 3,000-person company with 90 in the Bay Area is under the size cap: the cap counts Bay Area people, not worldwide. A company with 251 in the Bay Area gets no contact search and no cold email. (Task 3)
7. An interested reply from a 400-person company reaches a person like any other reply. The size cap never touches people who come to us. (Task 5)

## API reference

Read from each listing in December 2026. **Confirm every input name on the actor's Input tab at the start of its task**, and save one real response as a fixture.

| Actor | Inputs | Outputs used | Listed price |
| --- | --- | --- | --- |
| `harvestapi~linkedin-post-search` | `searchQueries` (500 characters and 5 operators each), `postedLimit: "24h"`, `sortBy: "date"`, `maxPosts` | `content, linkedinUrl, author, postedAt` | $1.50 to $2 per 1,000 |
| `harvestapi~linkedin-job-search` | `postedLimit`, `titleInclude`, `maxItems`; query and location names unconfirmed | `title, company, location, workplaceType, postedDate, descriptionText` | From $1 per 1,000 |
| `harvestapi~linkedin-profile-search` | `searchQuery`, `currentJobTitles`, `yearsAtCurrentCompanyIds: ["1"]` (under a year), `profileScraperMode: "Short"`, `takePages`; location name unconfirmed | `linkedinUrl, currentPosition, location, _meta.pagination.totalElements` | $0.10 a page |
| `harvestapi~linkedin-company` | Company URLs or names; input name unconfirmed | `name, website, employeeCount, locations, fundingData` | From $2.50 per 1,000; another line says $4 |
| `harvestapi~linkedin-company-employees` | `companies`, `profileScraperMode`, `jobTitles`, `maxItems`; location name unconfirmed | `firstName, lastName, headline, location, experience` | $4 short, $8 full, $12 with email search per 1,000 |
| `account56~email-verifier` | `emails` | `email, result` | $1 per 1,000; catch-all and unknown are free |

Run them with `POST https://api.apify.com/v2/actors/{actorId}/run-sync-get-dataset-items`. It times out after 300 seconds without stopping the run, so use an asynchronous run plus polling for anything over 100 results.

Free sources:

| Source | Address |
| --- | --- |
| Greenhouse | `https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` |
| Lever | `https://api.lever.co/v0/postings/{site}?mode=json` |
| Ashby | `https://api.ashbyhq.com/posting-api/job-board/{name}` |
| SEC Form D | EDGAR daily index and filings; at most 10 requests a second, with a contact email in the User-Agent |

---

### Task 1: Apify client with spending caps

**Files:** Create `src/bdr/adapters/apify.py`; migration for `ApiCall(actor, input_hash, status, items, cost_usd, created_at)` and `ApiCache(key unique, payload, expires_at)`. Test: `tests/test_apify.py`

**Interfaces — Produces:** `ApifyClient.run(actor: str, input: dict, max_usd: float, cache_days: int = 0) -> list[dict]`; `BudgetExceeded`; `FakeApify(responses: dict[str, list[dict]])`; `spend_today(session) -> float`

- [ ] **Step 1: Write failing tests:** `maxTotalChargeUsd` is always sent; the same input inside the cache window makes no second call; the call that would pass the daily or monthly cap raises `BudgetExceeded` and posts one alert, not one per call; a timeout polls the existing run and never starts a second; empty results are never cached; the token goes in the `Authorization` header and never in a URL or log.
- [ ] **Step 2: Implement. Step 3: Run** `uv run pytest tests/test_apify.py -q`. Expected: pass.
- [ ] **Step 4: Try it** with one verification of your own address. Expected: one row in `ApiCall` with its cost.
- [ ] **Step 5: Commit** `feat: apify client with budget caps`

### Task 2: LinkedIn trigger feeds

**Order (relay 023):** new workplace hire and new office are the top two triggers. Plan 2 (new office, free feeds) still comes first; in this plan the new-hire feed is built first.

**Files:** Create `src/bdr/radar/linkedin_feeds.py`, `src/bdr/radar/queries.yaml`; extend `OfficeSignal.kind` with `"office_post"`, `"office_manager_job"`, `"new_office_manager"`; migration for `SeenPerson(linkedin_url unique, company_name, title, first_seen_at)`. Test: `tests/radar/test_linkedin_feeds.py`

**Interfaces — Produces:** `OfficePostFeed`, `OfficeJobFeed`, `NewManagerFeed`, each implementing `Feed` from plan 2.

| Feed | Runs | Search |
| --- | --- | --- |
| Office posts | Weekdays | "new office", "we moved", "office opening", "return to office", each with San Francisco, Oakland, San Jose, Palo Alto or Bay Area; last 24 hours; 50 posts per query |
| Office jobs | Weekdays | Office manager, workplace manager, workplace experience, facilities manager; Bay Area; last 24 hours |
| New managers | Mondays | Same titles, Bay Area, under a year in the role; compared with last week |

**Read for meaning, not keywords.** Keywords only decide what we collect. A model decides what it means. `read_post(post, company) -> PostRead(event, why, office_related: bool, strength: 0-3, quote)` asks one question: "Does this suggest people are, or soon will be, spending time together in a Bay Area office?" The post does not need to mention coffee, an office or a move. Examples that count: a first all-hands in person, a team lunch photo, "come say hi at our place in SoMa", a new workplace dog policy, 20 new starters in one week.

Posts are collected three ways:

| Way | How | Budget |
| --- | --- | --- |
| Watchlist | Every new post from about 500 good-fit Bay Area companies, whatever the topic: `harvestapi~linkedin-company-posts`. The top 100 every weekday, the rest weekly | About $20 a month |
| People there | Posts by employees of watchlist companies: post search with `authorsCompanies` and broad words such as team, office, San Francisco | About $15 a month |
| Open net | The keyword searches above, to find companies not on the list yet | As above |

- **Practice test.** `evals/posts.jsonl` holds 100 real posts labeled by the user: score 0 to 3 and why. Include slang, emoji, sarcasm, other languages, reshares, remote companies and coffee posts with no office meaning. Posts cannot start outreach until ALF agrees on "starts outreach or not" for at least 90, with no 0 scored as 3. Every later correction in Slack is added to the set, and any prompt or model change must pass it again.
- **Second look.** When confidence is under 0.7, or a post scores 3, `WRITER_MODEL` reads it again without seeing the first answer. If they disagree, the lower score is used and the post is shown to a person.
- **Photos.** When the caption is vague and the company is a strong fit, look at up to 2 images. Ask only what the place and event are. Never identify, count by type or describe the people. A photo alone scores 2 at most.
- The watchlist fills itself: any company that qualified, plus imported lists. Drop a company after 90 days with no posts.
- Strength 3 can start outreach. Strength 1 or 2 raises the score, and two within 30 days count as one trigger.
- Every Friday ALF reads the posts that led to good leads, suggests up to 5 new searches, and drops the worst. New searches run as a small test first.
- Emails never quote or mention a personal post, except a public request for recommendations.

**Second batch, added once the first three feeds work.** Same Apify account and tools. Each is one entry in `queries.yaml` plus one parser, so adding or removing one is cheap.

| Trigger (`kind`) | How it is found | Starts outreach? |
| --- | --- | --- |
| `asking_for_vendor` | Posts asking for office coffee, snack or workplace vendor recommendations | Yes, hot. Over the size cap: flag for a person, no email |
| `lease_or_build_post` | Brokers, architects, builders and furniture firms naming the company they worked for | Yes, the named company, after a second source |
| `return_to_office` | News or posts saying a company is requiring or adding office days | Yes, if public |
| `hiring_surge` | 10 or more open Bay Area roles marked on-site or hybrid, from job boards and job search | Yes |
| `new_city` | First job posts in a Bay Area city where the company had none | Yes, after a second source |
| `new_leader` | A new head of people, operations, workplace or finance, under 90 days | Yes, that person or their workplace lead |
| `champion_moved` | A past customer contact now works at another Bay Area company; Brewbird stage only | Yes, hot |
| `office_event` | Posts about team lunches, open houses or culture events at a Bay Area office | Score only |
| `headcount_growth` | Bay Area count up 15% or more since the last check | Score only |

Emails refer to the news, never to having watched someone's profile or posts, except when the person publicly asked for recommendations. Only public posts are read, never through anyone's own LinkedIn login.

- [ ] **Step 1: Write failing tests:** a post with none of the keywords but a clear office signal is found through the watchlist; two readers who disagree give the lower score; a photo alone never starts outreach; no image answer describes a person; the eval blocks outreach from posts when it fails; a post that mentions coffee but has no office meaning scores 0; a remote company's offsite photo is not an office signal; an old post shared again is not new; a broker's post naming its tenant becomes a signal for the tenant, never for the broker; a broker's listing with no tenant is dropped; a hiring surge ignores remote roles and staffing agencies; an old recommendation request over 14 days is dropped; `champion_moved` requires a real past contact in HubSpot; posts by recruiters and coffee vendors are dropped; a post with no Bay Area location is dropped; the first new-manager run fills the baseline and reports nobody; the second reports only people not seen before who started within 90 days; an unknown start date is not reported; a partial run does not update the baseline; a workplace manager employed by CBRE, JLL, Sodexo, Aramark or another outsourcer on the `outsourced_employers` list is "client unknown"; a person who changes company is reported again; job posts from staffing agencies are dropped.
- [ ] **Step 2: Implement. Step 3: Run,** expect pass.
- [ ] **Step 4: Try each feed once.** Record cost and useful results in `docs/decisions.md`. Remove any query under 1 useful result in 20. Keep a table of cost, useful results and later meetings for every trigger; ALF uses it in plan 5 to suggest what to add or drop.
- [ ] **Step 5: Commit** `feat: linkedin trigger feeds`

### Task 3: Company match and qualification

**Files:** Create `src/bdr/research/{company,jobs_boards,funding,qualify}.py`. Modify `src/bdr/company.py` and `companies/*.yaml` to add `max_bay_area_employees: 250` and `too_obvious: [...]`, a list of company names a person keeps. Test: `tests/research/test_company.py`, `tests/research/test_qualify.py`

**Interfaces — Produces:**
```python
class CompanyFacts(BaseModel):
    name: str; website: str | None; linkedin_url: str | None
    total_employees: int | None; bay_area_employees: int | None
    bay_area_capped: bool = False            # true when we stopped counting at max_bay_area_employees + 1
    work_style: Literal["in_office","hybrid","remote","unknown"]
    days_in_office: int | None
    headcount_basis: Literal["company_stated","linkedin_count"] | None
    known_names: list[str] = []; known_domains: list[str] = []   # former, legal and trading names
    recent_layoff_on: date | None = None
    funding: str | None; sources: list[str]
class Qualification(BaseModel):
    decision: Literal["qualified","verify_on_call","potential_dq","too_large_for_outbound"]; reason: str
```
`match_company(name, address, website) -> CompanyMatch`; `gather_facts(match) -> CompanyFacts`; `size_check(facts, company) -> Literal["under_cap","too_large_for_outbound","unknown"]`; `qualify(facts, company) -> Qualification` and `tier(facts, triggers, today) -> "top" | "standard"`, both pure functions.

Order, stopping when ruled out. **Size comes early, before paid lookups:**

1. The name is in `too_obvious`: `too_large_for_outbound`, with no lookup at all.
2. Website and Tavily.
3. LinkedIn company, for total size.
4. Bay Area headcount, counted only as far as needed:
   - Under 25 people worldwide: stop before the headcount call.
   - Total size at most the cap: the Bay Area count cannot pass the cap, so only check the minimum.
   - Total size over the cap, or unknown: read `totalElements` from the profile search with company and Bay Area filters. If that count isn't reliable, count with company employees up to the cap plus one (251). Reaching 251 means `too_large_for_outbound`.
5. Job boards for work style, but only for companies under the cap.

Unknown size is still `verify_on_call`: a call task, never a cold email.

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.parametrize("bay,style,expected", [
    (25, "in_office", "qualified"),  # company_stated in every row
    (24, "in_office", "potential_dq"),
    (40, "hybrid", "qualified"),    (39, "hybrid", "potential_dq"),
    (60, "remote", "potential_dq"), (None, "in_office", "verify_on_call"),
    (45, "unknown", "verify_on_call"), (12, "unknown", "potential_dq"),
    (250, "in_office", "qualified"),                  # exactly the cap is allowed
    (251, "in_office", "too_large_for_outbound"),
])
def test_cutoffs(bay, style, expected): ...

def test_large_company_with_small_bay_area_office_is_under_the_cap(): ...  # total 3000, bay 90 -> qualified, counted by profile search
def test_too_large_stops_research(): ...           # 251 -> no contact search, no email lookup, no draft
def test_too_obvious_name_spends_nothing(): ...    # name in too_obvious -> too_large_for_outbound, zero Apify calls
def test_small_total_skips_the_bay_area_count_for_the_cap(): ...  # total 200 -> only the minimum is checked
def test_unreliable_total_counts_to_cap_plus_one(): ...  # maxItems 251; 251 found -> too_large_for_outbound
def test_cap_comes_from_the_profile(): ...         # max_bay_area_employees 100 -> 101 is too_large_for_outbound
def test_unknown_size_is_verify_on_call(): ...     # every count fails -> verify_on_call, never a cold email

def test_global_size_does_not_qualify_a_small_local_office(): ...  # total 5000, bay 8 -> potential_dq
def test_same_name_different_website_needs_a_human(): ...
def test_every_known_fact_has_a_source(): ...
def test_job_posts_set_work_style(): ...   # two posts saying "3 days a week in our SF office" -> hybrid, 3
def test_one_job_post_is_not_enough(): ...  # -> unknown
def test_linkedin_count_near_cutoff_is_verify_on_call(): ...  # within 10 above the cutoff
def test_zero_results_is_unknown_not_zero(): ...
def test_recent_layoff_holds_outreach(): ...  # within 90 days -> hold and tell a human
```

- [ ] **Step 2: Implement.** For headcount, first try profile search with company and location filters and read `totalElements`, which costs one page. If it does not match by hand, use company employees with `maxItems` set to the cap plus one (251). When total size is at most the cap, count only far enough to check the minimum.
- [ ] **Step 3: Run,** expect pass.
- [ ] **Step 4: Calibrate.** Check 10 companies by hand on LinkedIn, including at least 2 with between 200 and 300 people in the Bay Area. Expected: at least 9 land on the right side of the cutoffs and the cap. Record both methods' results and costs.
- [ ] **Step 5: Commit** `feat: company matching and qualification`

### Task 4: The right person and a verified email

**Files:** Create `src/bdr/research/contacts.py`, `src/bdr/research/verify.py`. Test: `tests/research/test_contacts.py`

**Interfaces — Produces:** `find_contacts(match) -> list[Person]`, best first, at most 3; `Person(first_name, last_name, title, linkedin_url, rank, location, started_on, email, email_status, phone, phone_type: "direct" | "main_line" | None)`; `find_phone(person, company) -> Phone | None`; `verify(email) -> Literal["ok","catch_all","unknown","invalid","disposable","error"]`; `next_channel(person) -> Literal["email","call","skip"]`; `find_contacts` also takes the trigger, and `Person` has `email_source: Literal["found","guessed"]` and `site: str | None`

- [ ] **Step 1: Write failing tests:** three people picked have three different roles; never two from the people team; office manager outranks executive assistant; an EA outranks HR; people outside the Bay Area are skipped unless the title covers all offices; someone whose current job is elsewhere is skipped; `ok` gives email; `catch_all` and `unknown` give call; `invalid` and `disposable` try the next person; a guessed address goes to a call even when it verifies, because it may belong to someone else; a shared inbox such as office@ goes to a call; an address on a domain that is not the company's is rejected; an address that does not fit the name is rejected; a new-manager trigger contacts only that person; when the site is unknown the email says "[Company]'s Oakland office", never "your office"; a suppressed address is skipped before any money is spent; the main line belongs to the right Bay Area office; a paid direct number is bought only for top companies and interested replies; a number marked do not call is never returned.
- [ ] **Step 2: Implement.** Get addresses from the employee search's email mode, for the top 3 people only. Every address goes through the verifier. Leave an `EmailFinder` interface so Apollo can be added at the Brewbird stage. Phones, cheapest first: the office main line from the company website, then the office's Google Maps listing (`compass~crawler-google-places`, about $1.50 per 1,000), then a direct number already in HubSpot, then Apollo at the Brewbird stage for top companies and interested replies only. The call card says direct or main line, and who to ask for.
- [ ] **Step 3: Run,** expect pass. **Step 4: Commit** `feat: contact finding and verification`

### Task 5: Trigger to draft

**Files:** Create `src/bdr/research/pipeline.py`; modify `src/bdr/workflow.py`, `src/bdr/adapters/chat.py`, `src/bdr/rules.py`. Test: `tests/research/test_pipeline.py`

**Interfaces — Produces:** `research(candidate_id) -> LeadResult`; `import_lead(result) -> contact_id`. Consumes `Workflow.start`.

- [ ] **Step 1: Write failing tests:** a qualified company produces one contact, one trigger and one draft; `verify_on_call` produces a call task that says what to confirm; `potential_dq` appears in the digest with its reason and goes no further; an expired trigger produces nothing; in proof mode a researched person's card has no Approve button, and approving through the API is still refused; a company already in progress is not started twice; a standard company gets one contact, and a second only after email 2 goes unanswered; a top company starts 2 or 3 within 2 business days of each other, each with an angle that fits their role; an addition never happens after a reply; when every contact has ended, the company rests 90 days unless a new trigger arrives; a booking stops the others; one person's unsubscribe stops only that person unless they speak for the company; one failing source leaves the fact unknown and the rest continues; the new blockers `email_not_verified`, `trigger_expired`, `recent_layoff` and `too_large_for_outbound` stop a cold send in live mode; `too_large_for_outbound` appears in the digest with its count and source and gets no contact research; an interested reply from a 400-person company gets the normal reply card, draft and call task; a referral, inbound form, website visitor or hand-added lead at a company over the cap goes to a person, never to a cold sequence; a public vendor request from a company over the cap is flagged for a person and sends no email; a permit-only trigger uses the neutral opener; a permit cost or floor in the body is flagged `creepy_detail`; an engaged reply or company-wide refusal holds the other contacts.
- [ ] **Step 2: Implement.** The Slack card shows trigger, headcount, work style, person, email status, draft, sources and what the lead cost.
- [ ] **Step 3: Run,** expect pass. **Step 4: Commit** `feat: trigger to draft pipeline`

### Task 6: Prove it on 50 real companies

**Files:** Create `evals/research.csv`, `evals/research.py`, `docs/results.md`

- [ ] **Step 1:** Pick 50 real companies from the radar. A person fills in the right answer for each: match, qualified or not, best contact.
- [ ] **Step 2:** Run the pipeline in research-only mode and compare.
- [ ] **Step 3:** Fix the largest group of mistakes, adding a test for each. Repeat.
- [ ] **Step 4:** Write `docs/results.md`: accuracy, share with a verified email, cost per lead, best trigger source.

**Done when:** at least 90% agreement on qualified or not, no wrong-company matches, and cost per finished lead is known.

### Task 7: The outbound day

This is what makes it a BDR and not a set of parts. It runs by itself every workday. It does not need ALF; plan 5 later lets ALF make the choices.

**Files:** Create `src/bdr/outbound/{day,intake}.py`; migration for `OutboundDay(day unique, started, held, drafts, sent, calls_queued, replies, notes)`. Modify `src/bdr/worker.py`, `src/bdr/cli.py`, `src/bdr/adapters/chat.py`. Test: `tests/outbound/test_day.py`, `tests/outbound/test_intake.py`

**Interfaces — Produces:**
- `run_outbound_day(today) -> OutboundDay`
- `clears_bar(lead, today) -> BarResult(passed, missing: list[str], score)`: a pure function. **Quality sets the number, not a quota.** Every company that passes is started, whether that is 6 or 31. All must be true: `decision` is "qualified", which also means at or under the size cap; the right person is found with a verified email; not blocked, owned, resting or in progress; and a reason, meaning a live trigger with score 3 or more, a due comeback, or a strong fit (40 or more in the office, and an office, workplace or facilities manager as the contact)
- `room_for_new(today) -> int`: a safety ceiling, never a target. The smaller of `MAX_NEW_COMPANIES_PER_DAY` and what inboxes can carry over the next 9 workdays, counting the follow-ups each new company will need. The setting starts at 12 while inboxes ramp up. A person raises it to 25 after 10 clean workdays, and higher only with more inboxes
- Everything promising gets researched. Qualified companies that do not fit today go to a ready pool, ranked with tomorrow's; none are thrown away. The recap says how many are waiting, which is the signal to add inboxes or callers
- `choose_new(candidates, room, today) -> list[Choice(candidate, reason)]`, best first: promised dates, then hot and new triggers, then good fits with no trigger
- `import_list(rows, source, by) -> ImportResult(ready, too_small, too_large, owned, blocked, unmatched)`. An imported list is cold outreach, so the size cap applies. A lead a rep adds by hand is not, and goes to a person

| Pacific time | Step |
| --- | --- |
| 6:00 | Pull every feed, comebacks and imported lists |
| 6:30 | Drop anyone blocked, owned, resting or already in progress |
| 7:00 | Research everything promising, best first; start all that clear the bar, up to the ceiling, and add the rest to the ready pool |
| 8:00 | Post the morning message, first-email drafts and due follow-ups for approval; publish the call queue |
| 9:00 to 17:00 | Send what is approved, spread across inboxes; replies and calls interrupt at any time |
| 17:00 | Post the recap: started, sent, calls, replies, meetings, held and why, plan for tomorrow |

**No trigger is not a reason to stop.** Triggers go first. When there is room left, start strong fits that clear the bar. If none do, leave the room empty. Sources: imported lists, companies the radar qualified earlier, and office, workplace and facilities managers found by profile search at Bay Area companies. At the Brewbird stage, add old lost deals and unowned accounts. The opener uses their role, the way Henry's main sequence does: "Saw you oversee facilities at [Company]." Never invent a trigger. Every contact records `reason: "trigger" | "good_fit" | "comeback"` so results can be compared.

**Be scrappy: when one door is shut, try the next.** `next_move(company) -> Move`:

| What happened | Next move |
| --- | --- |
| No answer after Phase 2 | Second person, different role, different angle |
| Email bounced or cannot be verified | Call the main line and ask who handles office coffee |
| They left the company | Find who replaced them |
| Out of office | Contact the backup they named |
| Wrong person | Ask who it is; if silent, try the next role |
| Main line gave a name | Research that person and start them |
| Everyone tried, no answer | Rest, then return in 90 to 120 days with a new person or reason |
| A new trigger appears while resting | Come back early with it |

It never retries someone who opted out, never passes 3 people at once, and never goes around a company-wide no.

**The day is a rhythm, not a cage.** Work runs at the speed its value deserves:

| Speed | What |
| --- | --- |
| At once | Replies, opt-outs, bookings, inbox trouble |
| Same day (`hot`) | Someone asks for vendor recommendations, a past customer contact changes jobs, a company announces a move, a workplace manager starts at a top company, or a second signal lands on a company we are already watching |
| Next morning | Permits, registrations, ordinary posts, lists, comebacks |
| Weekly | New-manager comparison, results, lessons |

LinkedIn posts are checked at 6:00, 11:00 and 14:00, reading only what is new. `run_hot_lane(signals, now) -> list[Choice]` researches hot ones at once and posts the draft within the hour. A quarter of the day's ceiling, rounded up, is held for them until 14:00, then released to the next best company. Hot triggers found after 15:00 or on a weekend go first the next workday. Being fast never skips a check.

- [ ] **Step 1: Write failing tests:** 6 companies over the bar and a ceiling of 25 starts 6; 40 over the bar starts the best 25 and puts 15 first in line tomorrow; a slow day never lowers the bar; `missing` names every reason a company failed; ALF cannot override a failed bar; starting today never leaves a follow-up without inbox capacity later; a hot trigger at 11:00 has a draft by 12:00 and does not wait for morning; unused hot places are released at 14:00; a hot trigger on Saturday is first on Monday; a second signal on a company in progress moves it up the call queue and starts no second sequence; follow-ups get inbox capacity before new companies; all promising companies are researched until the budget is spent; qualified companies over the limit are first in line tomorrow; a waiting company is rechecked before it starts; nobody is started twice; triggers fill the room before good fits; with no triggers the day still starts good fits, using the role opener; a good-fit email never claims news; each row of the next-move table; fewer good leads than room starts fewer and says so, never lowering the bar; a holiday starts nothing; a rerun after a crash continues without duplicates; one failed feed does not stop the day; the recap matches the database; an imported list goes through the same matching, qualification and blocking as everything else; in proof mode real companies stop at drafts and only test contacts can be emailed.
- [ ] **Step 2: Implement** each step as a job. **Step 3: Run,** expect pass.
- [ ] **Step 4: Full rehearsal.** `uv run python -m bdr.cli demo-day` runs 12 made-up companies through two weeks at demo speed, emailing plus-addresses of your test inboxes such as `you+dana@gmail.com`, with a mix of yes, no, out of office, referral, stop and silence. Expected: every contact ends in the right place, limits hold, and the recap adds up.
- [ ] **Step 5: Commit** `feat: self-running outbound day`

**Done when:** it runs 5 workdays in a row in proof mode with nobody starting it by hand.

### Task 8: Every other source

**Later in this task, not first: the neighbor tasting (relays 021, 023).** Brewbird does it by hand (Dec 21, 100 Pine Street), but the data shows about 55 companies reached for 1 meeting. ALF reads tastings from the HubSpot deal stage (Onsite Tasting), finds companies in the same building, checks owners and the size cap, reaches out naming the tasting, and logs every touch so the play can be judged.

**Files:** Create `src/bdr/radar/sources.yaml`, `src/bdr/radar/registry.py`, one parser per source in `src/bdr/radar/extra/`. Test: `tests/radar/test_registry.py`, one test file per parser with a saved real response.

**Interfaces — Produces:** `active_feeds(settings) -> list[Feed]`; `source_report(since) -> list[SourceStats(name, cost_usd, found, useful, contacted, meetings)]`

Every source, including those from plan 2 and Task 2, is one entry in `sources.yaml`: `name, enabled, mode: "start" | "score", schedule, max_usd_per_week, stage: "proof" | "brewbird"`.

| Source | How | Mode |
| --- | --- | --- |
| Palo Alto permits | City open-data file; Apify `elkhorn-data~south-bay-building-permits` as backup | start |
| Other Bay Area permits: Oakland, Berkeley, Mountain View, Sunnyvale, Santa Clara, Redwood City, South San Francisco | City portal first, then a permit tool on Apify. If a city has neither, write that in `docs/decisions.md` and skip it | start |
| Company news and press releases | Tavily: new headquarters, new Bay Area office, return to office | start |
| Events at company offices | Luma through Apify, Eventbrite through Tavily | score |
| "Best places to work" lists | Tavily, once a quarter; also feeds the good-fit pool | score |
| Break room, pantry, kitchenette, cafe in permit text | Existing permit feeds | score |
| Funding | SEC Form D and funding news | score |
| Layoffs | California WARN list and news | hold |
| Office reviews mentioning coffee, snacks or perks | Glassdoor through Apify; never mentioned to a prospect | score |
| Neighbors of customers and tastings | Google Maps through Apify | start, once a person confirms |
| Website visitors | Brewbird's RB2B, Bay Area only; top of the call list; never mention the visit; any size, no size cap | start, `brewbird` stage |
| Inbound forms | Brewbird's HubSpot; a person within 1 working hour; any size, no size cap | start, `brewbird` stage |
| Old lost deals and unowned accounts | Brewbird's HubSpot | start, `brewbird` stage |

- [ ] **Step 1: Write failing tests:** a disabled source never runs or spends; a `score` source alone never starts outreach; a `hold` source stops outreach; one failing source does not stop the others; two sources reporting one event make one trigger with both listed; a `brewbird` source cannot run in proof mode; a source over its weekly budget stops and says so.
- [ ] **Step 2: Build the registry and move existing feeds into it. Commit** `feat: source registry`
- [ ] **Step 3: Add sources one at a time,** top to bottom. For each: save a real response, write the parser test, implement, run it once, read the first 20 results, record useful out of 20 and cost, commit.
- [ ] **Step 4: Switch on only what earns it.** A `start` source needs at least 5 useful out of 20 to be enabled. `source_report` posts every Friday. A source with no useful result in 3 weeks is flagged for removal.

**Done when:** every source in the table is built and measured, or has a written reason why not.

## Finishing this plan

End with a live run on Railway, and list what was never tried live (decided 2026-12-30).
