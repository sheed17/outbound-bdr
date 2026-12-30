# New-Office Radar Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every weekday morning, Slack shows a short ranked list of Bay Area companies opening or building an office, each with proof.

**Architecture:** Feeds store raw city records. Cheap rules drop most of them. A model judges what is left, using web evidence. People rate each result in Slack. This plan sends no email and only reads outside data.

**Tech Stack:** Same as plan 1, plus Socrata and CKAN over httpx, and Tavily.

**Spec:** `docs/design.md`, sections "Trigger engine" and "Stack".

## Global Constraints

- Requires plan 1, Tasks 1, 4, 6 and 7.
- Read-only. Nothing here creates a contact or an email.
- Every item shows a link to its source. No source, no item.
- At most 15 items a day and 30 Tavily searches a run.
- Unknown stays unknown. Never guess a headcount or a company match.
- LinkedIn data is not used in this plan.

## Review Focus

1. A company in both the permit and the business feed shows once, with both sources. (Task 2)
2. A business registered in San Francisco but located elsewhere is judged on its real city. (Task 1)
3. A start date months away is kept as an early signal, not dropped as bad data. (Task 1)
4. A feed is down: the digest still goes out and says which feed is missing. (Task 3)
5. The first run finds years of records: only the last 14 days are considered. (Task 1)

## Verified feed details

Seen on live records in December 2026. Re-check field names at the start of Task 1.

| Feed | Address | Useful fields |
| --- | --- | --- |
| SF businesses | `https://data.sf.gov/resource/g8m3-pdis.json` | `uniqueid, ownership_name, dba_name, full_business_address, city, business_zip, dba_start_date, location_start_date, self_reported_naics_code, mail_city, data_as_of` |
| SF permits | `https://data.sf.gov/resource/i98e-djp9.json` | `record_id, permit_number, description, status, status_date, existing_use, proposed_use, estimated_cost, filed_date, issued_date, street_number, street_name, street_suffix, zipcode` |
| San José permits | CKAN on `https://data.sanjoseca.gov` | Find the active-permits resource ID and fields in Task 1 |

The old `data.sfgov.org` address redirects. Empty fields are left out of a record. `location_start_date` can be in the future. Permit feeds are mostly homes.

---

### Task 1: Feeds

**Files:** Create `src/bdr/radar/feeds.py`, a migration for `RawRecord(source, external_id, payload, event_date, first_seen_at)` unique on source and external ID. Test: `tests/radar/test_feeds.py` with saved JSON fixtures.

**Interfaces — Produces:** `OfficeSignal(source, external_id, company_name: str | None, address, city, zip, event_date, kind: Literal["lease_news","registered","permit_filed","permit_issued"], description, naics, cost: int | None, source_url)`; `Feed.fetch(since: date) -> list[OfficeSignal]`; `ingest(session, feed, since) -> list[OfficeSignal]` returning new records and records whose status changed. `OfficeSignal` also has `person_linkedin_url: str | None` and `person_started_on: date | None`, used in plan 3.

**Build `LeaseNewsFeed` first.** Local real-estate news names the company, address and size, which permits often do not. Search Tavily each morning for office leases, limited to `news.theregistrysf.com`, `therealdeal.com` (San Francisco) and `bizjournals.com/sanfrancisco`, from the last 7 days. One item per company and address, `kind="lease_news"`, with square feet and a new, expansion or renewal label. Store the facts and the link, never the article text beyond a short quote. New leases and expansions are strong; renewals only score. "Confidential tenant" is kept as tenant unknown. Skip paywalled pages. At most 5 searches a day, counted in the 30-search cap.

- [ ] **Step 1: Save fixtures.** Check whether permits have a suite or tenant field. Fetch 20 real records from each feed. Record the San José resource ID and fields in `docs/decisions.md`.
- [ ] **Step 2: Write failing tests:** a lease story gives the tenant, not the landlord or broker; the same lease in two outlets is one item; a renewal does not start outreach; missing fields become `None`; `city` comes from the business location, not `mail_city`; a future `location_start_date` is kept; the second ingest of the same records returns none; a permit that moves from filed to issued is returned again; one that is cancelled expires its trigger; a renamed or missing required field in over 20% of rows raises `FeedShapeChanged`; zero rows from a normally busy feed, or `data_as_of` over 7 days old, marks the feed "suspect"; the default window is 14 days; results are paged past 1,000 rows; a business new to the feed with an old start date is stored but not returned.
- [ ] **Step 3: Implement. Step 4: Run** `uv run pytest tests/radar -q`. Expected: pass.
- [ ] **Step 5: Try it:** `uv run python -m bdr.cli radar-fetch --days 14` prints a count per feed.
- [ ] **Step 6: Commit** `feat: city data feeds`

### Task 2: Filter and merge

**Files:** Create `src/bdr/radar/filter.py`. Test: `tests/radar/test_filter.py`

**Interfaces — Produces:** `is_candidate(signal) -> tuple[bool, str]`; `merge(signals) -> list[Candidate]`, where `Candidate(company_name, address, city, signals, score: int)`.

Rules: keep the nine Bay Area counties. Drop homes, restaurants, retail, salons, short-term rentals and sole owners registered under a personal name. Keep permits when either use contains "office", or the description mentions tenant improvement, office, workplace or conference room. Drop cancelled, withdrawn and expired permits. Drop permits whose proposed use is present and is not office, such as offices becoming apartments. Drop anything on the company profile's `do_not_pitch` list: roasters, coffee vendors, competitors, partners. Send schools, hospitals, government and food companies to a human. Mark coworking, virtual-office and registered-agent addresses `registration_only`. Drop permits under $50,000. Merge on normalized address plus suite, or normalized company name. Never merge on address alone. Also merge with candidates from the last 180 days: the same company, city and event is the same trigger.

Score: new lease or expansion in the news 5, permit issued 3, permit filed 2, registered 1; cost at least $250,000 adds 2, at least $1,000,000 adds 3 instead; two sources add 2; office-type NAICS (51, 52, 54, 55) adds 1.

- [ ] **Step 1: Write failing tests:** one per rule using real fixture records; "Acme, Inc." and "ACME INC" merge; different suites in one building do not; a permit with no suite never merges by address; a second source for the same move does not create a second item; an office-to-apartments permit is dropped; the reason for each drop is returned; exact scores for three examples.
- [ ] **Step 2: Implement. Step 3: Run,** expect pass.
- [ ] **Step 4: Check by eye.** Print 50 kept and 50 dropped records. Fix obvious mistakes and add each one as a test.
- [ ] **Step 5: Commit** `feat: radar filter and merge`

### Task 3: Evidence, judgment and digest

**Files:** Create `src/bdr/radar/{evidence,judge,digest}.py`. Test: `tests/radar/test_judge.py`, `tests/radar/test_digest.py`

**Interfaces:** Consumes `call_structured`, `Chat`, `enqueue`. Produces `search_evidence(candidate) -> list[Source(url, title, text, published_on)]`; `judge(candidate, sources) -> Verdict`; `run_radar(today) -> DigestResult`.

```python
class Verdict(BaseModel):
    event_type: Literal["opening","move","expansion","renovation","downsizing","closing","registration_only","unknown"]
    company_basis: Literal["named_in_record","named_in_source","inferred"]
    event_date: date | None; move_in_date: date | None
    claims: list[Claim]             # Claim(text, url, quote)
    company_name: str | None; website: str | None
    why_now: str                    # one sentence, supported by a source
    size_hint: Literal["under_25","25_plus","unknown"]
    work_style: Literal["in_office","hybrid","remote","unknown"]
    source_urls: list[str]; confidence: float
```

Only opening, move and expansion can lead to outreach. A permit usually does not name the tenant: `inferred` shows as "tenant unknown" and goes no further. Triggers expire 60 days after move-in, or 60 days after the event when move-in is unknown.

- [ ] **Step 1: Write failing tests:** a verdict citing a URL we did not supply is rejected; a quote that is not in the stored page text is rejected; an address-only permit where another tenant turns up in search is "tenant unknown"; a closing or downsizing never leads to outreach; an article older than 90 days, or undated, cannot be the only support; move-in over 90 days away is held with a wake-up date; a suspect feed is named in the digest instead of "Nothing new today"; confidence under 0.6 is hidden but stored; no search result means `unknown`, never a guess; the 30-search cap holds; a feed error still posts the digest and names the feed; an empty day posts "Nothing new today"; a rerun on the same day posts nothing twice.
- [ ] **Step 2: Implement.** One search per candidate, highest score first: `"<company>" new office <city>`. Permit-only candidates with no company name search the address instead. Schedule at 7:00 AM Pacific on weekdays through the job table.
- [ ] **Step 3: Run,** expect pass. Then run it for today and read the output yourself.
- [ ] **Step 4: Commit** `feat: daily new-office digest`

### Task 4: Ratings and the go or no-go number

**Files:** Modify `src/bdr/radar/digest.py`; migration for `Rating(candidate_id, rater, good: bool, reason)`. Test: `tests/radar/test_ratings.py`

- [ ] **Step 1: Write failing tests:** each item has Worth contacting and Not worth it buttons; "Not worth it" asks why (too small, not an office, already known, wrong area, old news); one rating per person per item, latest wins; the Friday summary shows the percentage worth contacting, by source and by reason.
- [ ] **Step 2: Implement. Step 3: Run,** expect pass.
- [ ] **Step 4: Commit** `feat: radar ratings`

**Done when:** over 5 working days and at least 30 rated items, people mark 70% or more as worth contacting. Below that, fix the filter using the reasons before adding another source.

## Finishing this plan

End with a live run on Railway, and list what was never tried live (decided 2026-12-30).
