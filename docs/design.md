# Autonomous BDR design

Dec 27, 2026 · @sheed

## Summary

The autonomous BDR is a cloud service that watches for buying signals, finds the right person, and emails them about that signal while it is fresh. It handles the replies, books the meeting, creates the deal for the account executive, and tasks a human whenever a call is needed.

**The bet: be first when an office needs coffee.** New offices and moves appear in 12 of the 28 closed-won deals that have notes. Today the only feed for that signal is one weekly web search. Public permit and business-registration data can turn it into a daily radar.

**The shape: rules in code, judgment in agents.** Every contact is a row in Postgres that moves through fixed states. Code owns timing, sending, suppression and HubSpot writes. Agents qualify, choose contacts, write, and read replies.

**How it gets to production.** Rasheed builds and runs the proof alone, on test domains and test inboxes, and keeps improving it. John Ellis, VP of Sales, supports the build. When the demo is green, it moves to Brewbird’s real domains, HubSpot and prospects.

**The business case.** Rasheed puts the current outbound vendor, Distill, at about $10,000 a month. HubSpot credits it with no deals since its June 9 launch. This system runs at an estimated $190 to $340 a month before production volume.

## What Brewbird’s data says

These figures come from the BDR Manager bot’s read of HubSpot, Slack and Drive on Dec 27, 2026. They have not been checked independently, and several samples are small.

| Finding | Evidence | What it changes |
| --- | --- | --- |
| A concrete trigger beats a generic sequence | Henry’s new-hire sequence turned 10 of 164 contacts into deals (6.1%); his general sequence turned 17 of 554 (3.1%) | Every first email leads with a signal |
| Office and workplace managers book most | 147 of 400 booked contacts, against 6 of 300 contacted with no deal | They rank first, ahead of executive assistants (23 of 400) |
| Bigger offices book | Median 59 in-office employees for booked accounts, 31 for dead ones | Office size feeds the priority score |
| Tasting the coffee sells it | Tried it before 12 of 28 annotated wins and 55 of 86 annotated open deals | Tastings are the second offer and the answer to a soft no |
| Opens matter, but not as pings | Opened emails book at 9.5% against 1.5%, yet reps ignored 95 of 99 open-triggered tasks in one week (relay 023) | Opens raise the company's priority score and never ping anyone. No tracking pixel in cold email unless a plan decides it is worth it |
| Lost deals are a warm pool | 173 of 191 closed-lost deals were lost for revivable reasons; 101 closed more than 90 days ago | First live audience |
| Opt-outs by reply are missed | 4 people asked to be removed by reply; no contact in the 90-day sequence group is flagged opted out | Automatic suppression from day one |
| HubSpot fields are mostly blank | Work status blank on 92.8% of companies, in-office headcount on 90.0%, email verification on 99.2% of contacts | Enrichment and email verification run before any send |

## Goals, non-goals and anti-goals

**Goals**

- The whole BDR workflow runs with no human input except phone calls and the approvals we choose to keep.
- HubSpot stays the source of truth. Every action is logged there, and the agent never works an account a rep is already working.
- The proof runs in the cloud, not on a laptop, and the same code goes to production.
- Every decision can be inspected afterwards: what the agent knew, what it decided, and why.

**Non-goals for the first version**

- AI phone calls. Calls are always tasked to a human.
- LinkedIn messages or connection requests. LinkedIn is a data source only.
- Ad pre-heat, retargeting and nurture campaigns from the Autonomous Revenue Engine diagram.
- A learned scoring model. The first version logs the data such a model would need.

**Anti-goals: these make it a failure even if it runs**

- An email to a customer, an open deal, an unsubscribed person, or an account another rep is working.
- A direct email to a channel-partner account. Those go through the coffee-service partner.
- An email that quotes pricing, savings or a pilot, or says something about the prospect that is not true.
- The same person getting mail from this system and from Distill, Celoia or a rep.
- Any damage to the reputation of brewbird.com.

## Henry’s playbook

Henry Lai is the model for the agent. From May to December 2026 he logged 8,379 emails, 2,837 calls, 116 meetings and 63 deals. His win rate on closed deals is 29.6% (8 of 27), against 17.3% for BDR-sourced deals overall.

| What Henry does | Evidence | What the agent does |
| --- | --- | --- |
| Goes to office and workplace managers | 13% of the people he emails, 42% of those who book (13 of 31) | Looks for this title first and does not settle for HR, which is 13% of his emails and 3% of bookings |
| Contacts several people at once | 4 of 6 multi-contact bookings started with 2 to 7 people on day one | Emails two well-matched people on day one, and a third only after silence |
| Opens with something specific | 23 of 31 booked contacts came from one-off outreach, not a sequence | Every first email is written for that person: role, city, new office or new job |
| Wins early | 8 of 10 first replies came within four touches; median 3.5 days | Puts the most effort into emails 1 and 2 |
| Sends a short second email | Emails 1 and 2 produced nearly all sequence wins | “Curious how the coffee setup is currently running at \[Company\]. Worth a quick chat?” |
| Answers fast | Median reply time 64 minutes | Draft ready within 5 minutes, and a nudge if nobody approves it within 30 |
| Rarely takes a soft no as final | A free pop-up offer turned a no into a meeting 11 days later | One pop-up or tasting offer, then a check-back in 3 to 4 months |
| Works alongside other vendors | “We actually work alongside all major pantry providers” | The standard answer to “we already have coffee” |
| Picks up the phone | 10 of 20 recent bookings came from cold calls, 7 from email | Call tasks are half the system, not a fallback |

**Email shape:** four or five one-sentence paragraphs, about 60 words, one line of proof from a similar customer, and one easy question.

**Worth testing, not proven.** In December, his cold emails sent from 3 to 6 PM got replies 14.3% of the time (9 of 63), against 2.0% before 9 AM (3 of 150). “\[Company\] x BrewBird” got 8.4% and “BrewBird for \[Company\]” got 1.4%. Both gaps are partly explained by automated late-stage follow-ups, which use the weaker subject line and may account for the early sends. “Your neighbors” got 13.6% on only 44 sends.

**What the agent cannot copy:** his years in the office-coffee industry, handling objections live on a call, and offering pilots. Those stay with people.

## Trigger engine

A trigger only fires an email when it answers “why this office, why now?” Everything else feeds the priority score.

**Triggers that start outreach**

| Trigger | Source | Today | First contact | Opening line is about |
| --- | --- | --- | --- | --- |
| New office or move | [SF business locations](https://catalog.data.gov/dataset/registered-business-locations-san-francisco), updated daily; [SF building permits](https://docs.datasf.org/i98e-djp9), weekly; San José permits; lease news | One weekly web search | Office or workplace manager, then operations | The new space and its opening date |
| Neighbor install or tasting | Customer addresses, install dates, the Rivian Stops calendar | Done by hand | Office manager in the same building or block | Coffee being poured next door this week |
| Champion changes jobs | Past contacts checked against LinkedIn data | Weekly, one rep’s book | The champion | They already know the coffee |
| New workplace leader | Job-change data for office, workplace and facilities titles | One rep’s sequence | The new hire | Their first 90 days |
| Lost deal ages past 90 days | HubSpot close date and lost reason | Partly, one rep’s book | Original contact plus one new one | The reason it was lost |
| Return-to-office change | News and careers pages | None | Workplace or people lead | More people in on office days |
| Their own timing | Dates mined from replies, call notes and out-of-office messages | Manual tasks | Whoever gave the date, or the named backup | “You asked me to check back in March” |
| High-intent website visit | RB2B, limited to Bay Area companies that fit | 3 to 9 usable tasks a week, team-wide | Office manager at that company | Office coffee, never the visit itself |

**Signals that raise or lower the score but never send alone:** funding ([SEC Form D](https://apify.com/publicrecords-api/sec-form-d-api) plus news), headcount growth, a job post for a workplace role, and [layoff notices](https://edd.ca.gov/en/jobs_and_training/layoff_services_warn), which hold outreach. Funding appears in only 3 of 28 annotated wins, and every vendor emails a newly funded company the same week.

**Stacking is the edge.** One signal starts a sequence. Two or more on the same account within 60 days move it to the front of the queue and create a same-day call task. A funded company that also files an office build-out permit is a far better bet than either signal alone.

**Speed targets**

- From signal seen to email ready: under 15 minutes.
- Sent at the next business-hours slot, or the next morning if it arrives late.
- Each trigger expires. A neighbor tasting is worthless after a few days; a new office stays useful until about 60 days after move-in.
- Speed is limited by the source. Weekly permit data cannot be acted on the same day, so daily sources come first.

**Every trigger earns its place.** Each one is scored on meetings booked per 100 contacts. A trigger that has not beaten the untriggered baseline after about 200 contacts is switched off.

## What the best teams do

The best-documented teams automate research and rules, then keep people on conversations.

| Company | What they built | What to copy |
| --- | --- | --- |
| [Ramp](https://www.unifygtm.com/the-jump/ramp-teardown) | An outbound system reported at about 30% of pipeline for years, shut down in Dec 2025 once rivals ran the same playbook on the same data. Reps now get ranked accounts, the reason, and a draft | Compete on data others lack: Brewbird’s installs, tastings and lost deals |
| [Vercel](https://tomtunguz.com/how-to-automate-inbound/index.md) | An inbound agent built by one engineer at about 20% time. The manager read every early email, then sampled about 1 in 100. A 1,000-line prompt gave way to 14 rules in code | Shadow the best rep, review everything first, keep rules in code |
| [Vercel’s build write-up](https://drew.tech/posts/building-vercels-first-gtm-agent) | Durable workflow, deep research before deciding, approval in Slack with the reasoning shown | The approval card in this design |

The Ramp account is published by Unify, which sells a competing product, and Vercel’s results are self-reported.

## How it runs

Eight stages take an account from a trigger to an account executive. Stages 1 to 4 run once per account, 5 to 7 per contact, and 8 on everything.

1. **Trigger.** A signal arrives, is matched to a company and a Bay Area office, and gets an expiry date. A rep can also hand over a list.
2. **Hold check.** The engine stops if the company is a customer, has an open deal, is disqualified, belongs to a channel partner, is owned by a rep, or was touched in the last 30 days. The same check runs again just before every send.
3. **Qualify.** Existing HubSpot and Clay values come first, then LinkedIn data for Bay Area headcount, then careers pages for work status. The thresholds are 25 or more in-office for a full-time office and 40 or more for hybrid. Each value is stored with its source.
4. **Find contacts.** Three to five people in this order: office or workplace manager, operations, facilities, executive assistant, people team. Every address goes through an email verifier.
5. **Sequence.** Email 1 leads with the trigger. Follow-ups go every three business days, up to four emails, without waiting for a call. Alongside them, a ranked call queue fills every caller slot each day, with interested replies first.
6. **Handle replies.** Every reply is classified, then answered, routed or suppressed.
7. **Book and hand off.** The agent offers two times from the account executive’s calendar. Once the prospect picks one, the engine updates headcount and work status, creates the deal in Discovery, assigns the account executive, sends a 30-minute invite, writes the notes and next step, and stops every other sequence at that company.
8. **Learn.** Each outcome is stored with its trigger, title, template and account facts. This becomes the training data for scoring.

## Lifecycle of one contact

Each contact is one row that moves between these states. Timers, replies, call outcomes and bookings are the only things that move it.

*Diagram: Every contact follows one path, and a reply can redirect it at any point (contact lifecycle · 11 states, 1 decision)*

human step\
Qualified · contact ready\
Email 1 · leads with trigger\
Call task · BDR phones\
Emails 2 to 4 · call before each\
Ended · no response\
Reply reader\
Draft reply · human approves\
Reply sent · wait for answer\
Offer 2 times · then send invite\
Booked · meeting is set\
Deal created · handoff to AE\
Stopped · or suppressed\
3 days later\
no answer\
no reply\
reply to any email\
question or objection\
asks to meet\
not interested, unsubscribe

The top row is a contact who never replies. A reply to any email drops to the reply reader. A call that books a meeting joins the path at Booked. Out-of-office and check-back replies pause the contact and return it to the top row on the date given.

## The agents

Six agents each make one kind of judgment and return a structured result. None of them sends an email or writes to HubSpot. Code checks each decision and carries it out.

| Agent | Decides | Checked by |
| --- | --- | --- |
| Signal reader | Whether a permit, article or job change is a real trigger, for which company and which office | Company match rules, expiry date, duplicate check |
| Qualifier | Bay Area headcount and work status from messy sources | Threshold rules in code |
| Contact finder | Which 3 to 5 people run the office or its vendors | Email verifier, suppression list |
| Writer | The trigger line, and reply drafts | Length, banned phrases, no links, no pricing, every fact traced to a source |
| Reply reader | What a reply means | Confidence floor, then the table below |
| Operator | Answers and commands in Slack | Permissions per command |

**What happens to each reply.** Shares come from 224 real prospect replies in the last 90 days. The remaining 36.6% were scheduling and active-deal messages.

| Reply | Share | Action |
| --- | --- | --- |
| Question | 19.2% | Answer from approved facts, then ask one routing question. Pricing goes to the account executive |
| Asks to meet | 12.9% | Offer or confirm a time and send the invite |
| Referral to a colleague | 10.7% | Thank the referrer, move them to BCC, offer the colleague two times |
| Out of office | 9.4% | Do not reply. Contact the named backup, and resume after the return date |
| Objection | 5.8% | Timing: set the date they gave. Fully remote: flag for disqualification |
| Not interested | 2.7% | Soft no: offer a free tasting once. Firm no: stop |
| Unsubscribe, in any wording | 1.8% | Suppress everywhere at once and flag it in HubSpot |
| Wrong person | 0.9% | Stop, then find the current office lead |

**Templates.** Email 1 is one trigger line followed by the approved pitch and “Open to a quick chat?” Later emails use the saved Phase 2 to 4 templates. The live templates have errors to fix before anything is automated: Phase 1 says “you current coffee offering”, Phase 4 says “leverage coffee as way to”, and Phase 3 says “patented roaster”, which may be meant to say brewer.

## Sending and deliverability

A cold-email platform handles sending, rotation and warm-up. The engine decides who gets what and when.

- **This can replace Distill’s email work.** Rotation is an off-the-shelf feature of a $94 a month sending tool. Distill also sends LinkedIn messages, which this system does not. Until any switch, Distill, Celoia and this system need one shared suppression list.
- **Domains that already exist.** getbrewbird.com and trybrewbird.com are live on Google Workspace with SPF and strict DMARC. Who controls them and how much they send is unknown. If they are idle, they could save weeks of setup.
- **brewbird.com stays out of it.** Reps send from it today, so the engine never does.
- **Rotation.** New threads spread across inboxes. One contact always hears from the same inbox.
- **Volume.** A new inbox starts at 5 to 10 emails a day. Published warm-up guidance ranges from [2 to 4 weeks](https://www.unifygtm.com/explore/warm-up-email-for-cold-outreach) to [4 to 6 weeks](https://instantly.ai/blog/how-to-achieve-90-cold-email-deliverability-in-2025/).
- **Health limits.** Mailbox providers expect complaints under 0.3% and bounces under 2% ([source](https://instantly.ai/blog/how-to-achieve-90-cold-email-deliverability-in-2025/)). An inbox pauses itself when it passes either.
- **No links in cold email,** including the signature. This is already the team rule. The opt-out is a plain sentence plus an unsubscribe header, with a postal address in the footer.

**The proof stage.** Throwaway domains with neutral names send only to test inboxes we control. They do not use the Brewbird name, and their results say nothing about real reply rates.

## Humans in the loop

ALF is its own entity: it does the whole job itself and hands off to a BDR only when a person is needed (locked 2026-12-30, see `docs/decisions.md`). **Claude is for when a person wants something from ALF; Slack is for when ALF has something to tell a person.**

| Place | Job |
| --- | --- |
| LLM chat (Claude, through ALF's MCP server) | Ask, direct, add notes, see what it did and why: "what did you do today", "prep me for this call", "leave this one alone and remember why" |
| ALF's Slack channel | The log, one line per event (`✉️ Emailed Mike Tran, Ridgeline`), details in the thread |
| A Slack ping | Only when a BDR is needed: who, what to do now, the phone number, what they said, what they care about, what ALF would say |
| Team channel (#bell) | One post per deal ALF creates |
| HubSpot | The record |

**Credit.** A BDR gets the credit for every meeting and deal ALF books: the deal's `bdr` field is a person, never ALF. It is whoever owns the company or contact, or else the next BDR in turn from config, who then gets the account's hand-offs too. ALF's part goes in its own field (`alf_sourced`, plus the trigger); `deal_source` stays `BDR`.

- **Call tasks.** The engine creates a HubSpot task for a BDR with the trigger, why the account qualified, what was sent, and whether the number is direct. A booking, a stop or a conversation changes the sequence at once; an unanswered call does not.
- **Immediate calls.** A positive reply or a stacked signal creates a call task due within the hour, matching the team’s rule for replies.
- **Approvals.** While an action is on `approve`, its drafts arrive in Slack with the trigger and Approve, Edit or Reject. Edits are saved to improve the writer. On `auto` the card becomes a one-line log entry.
- **Chat control.** Through the MCP server, anyone on the team can ask what is in flight or why an account was skipped, and can pause an account or stop all sending. Every action goes through the same checks as the cards.
- **Account executive handoff.** The deal carries the thread, the account facts and what the prospect asked about.

**Slack for the first version, not WhatsApp.** The agent has to start conversations itself, for alerts and approvals. On the WhatsApp Business Platform, free-form messages can only be sent inside a 24-hour window that opens when the user writes first, and anything outside it needs a pre-approved template ([Meta pricing docs](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing)). Slack has no such limit, supports buttons, and the team already uses it. The chat layer sits behind one interface, so WhatsApp can be added later.

## Guardrails

Autonomy is a setting per action, so trust can be raised one action at a time without changing code.

| Level | What happens | Starts here |
| --- | --- | --- |
| Shadow | The agent decides and drafts; nothing is sent or written | All real accounts |
| Approve | A human clicks before each send | Every email in the live pilot |
| Auto | Done at once: cold emails, follow-ups, replies it's sure about, and booking a clear free time; hands off to a BDR when a person is needed | The Deskpour proof (every recipient is Rasheed's own inbox); live only after John agrees in writing |

**Who the agent may work**

- It gets its own owner in HubSpot, so assignment workflows never hand its accounts to a rep.
- First pool: about 101 Bay Area deals lost more than 90 days ago, minus poor fits, current customers and open deals.
- Second pool: about 2,608 untouched Bay Area companies outside the A and B grades already routed to reps. These wait for a trigger, because many are small or ungraded.
- Off limits: every rep’s active book, and the 169 accounts in the January 4 launch plan.

**Hard rules**

- **Blocked before every send:** customers, open deals, disqualified or unqualified companies, channel-partner accounts, excluded or opted-out contacts, contacts that failed the RevOps gate, and anyone touched in the last 30 days outside this sequence.
- **Never written:** Lead Status, ICP score or grade, territory, or any value a rep confirmed on a call.
- **No double sends.** Every send has a unique key, so a crash or retry cannot repeat it.
- **Low confidence goes to a human.**
- **Kill switch.** One Slack command stops all sending.
- **Audit trail.** Every run stores its inputs, sources, output and model.
- **Tests before trust.** The reply reader is scored on past replies before go-live and after every prompt change. The bar is zero missed unsubscribes.

## Approaches considered

The pick is the third: a state machine that owns the lifecycle, with agents called at the judgment steps.

| Approach | What it is | For | Against |
| --- | --- | --- | --- |
| Buy an AI BDR product | A vendor agent that sources, writes and sends, such as [Instantly’s AI BDR](https://instantly.ai/ai-bdr) | Live in days | Cannot follow the phased templates, the human call step between emails, the Bay Area in-office qualification, or the HubSpot rules; decisions cannot be inspected |
| One autonomous agent loop | A single agent with tools that wakes up and decides what to do next for each account | Most flexible, least code | The same account can go two different ways on two runs; hard to audit; nothing structural stops a bad send |
| **State machine plus agents** | Fixed states and timers in Postgres; agents called for judgment only | Repeatable, inspectable, cheap to run, safe by construction | More up-front design; new behaviors need a new state or route |

**Where LangGraph fits.** LangGraph runs the operator, which works across all accounts: it looks at results and memory, tries something, checks it and proposes a change. Research can use it too if fixed steps fall short. It does not hold the multi-day waits. A contact waiting three days for a call outcome is a row with a due date, not a paused graph. Temporal’s engineers [make the same point](https://temporal.io/blog/temporal-langgraph-plugin-durable-execution): a LangGraph run lives in one process, and checkpoints save data without resuming execution by themselves. They sell the alternative, so weigh that, but the limitation is real. If the Postgres worker ever becomes a burden, Temporal is the upgrade path.

## Stack

Every outside service sits behind a small interface, so any one of them can be swapped without touching the pipeline.

**Core, built first**

| Layer | Pick | Note |
| --- | --- | --- |
| Code | New private repo, Python 3.12, FastAPI | Fresh start; no old code carried over |
| State and jobs | Postgres | Contacts, timers, approvals, audit log and suppression in one place |
| Agents | Direct model calls with structured output | LangGraph comes in when research needs multi-step loops |
| Models | Claude Opus 5.6 for writing, Claude Haiku 5.5 for reading replies | Model names live in config |
| Sending | Gmail API from two Google Workspace inboxes for the proof; Brewbird's own sender later | Behind one `Mailer` interface; follow-ups go into the same thread; replies and bounces are polled |
| CRM | HubSpot developer test account, then the real one | Free test account needs no approval |
| Approvals and alerts | Slack | Own workspace for the proof |
| Hosting | Railway, with Postgres | Any host that runs a web service, a worker and Postgres works |

**Data sources, in the order they are added**

| Source | Used for | Price |
| --- | --- | --- |
| San Francisco business locations and permits, San José permits | New offices and build-outs | Free |
| [Tavily](https://docs.tavily.com/guides/api-credits) | Office news, careers pages, proof behind each claim | 1,000 free credits a month |
| Greenhouse, Lever and Ashby job boards | Work status, and jobs in a new city | Free public APIs |
| [LinkedIn post search](https://apify.com/harvestapi/linkedin-post-search) | New-office and new-job posts from the last day | $1.50 to $2 per 1,000 |
| [LinkedIn job search](https://apify.com/harvestapi/linkedin-job-search) | Companies hiring office managers | From $1 per 1,000 |
| [LinkedIn profile search](https://apify.com/harvestapi/linkedin-profile-search) | New office managers, found by comparing each week with the last | $0.10 per 25 people |
| [LinkedIn company](https://apify.com/harvestapi/linkedin-company) and [employees](https://apify.com/harvestapi/linkedin-company-employees) | Total size, Bay Area headcount, contacts | From $3 and $4 per 1,000 |
| SEC Form D | Funding, for scoring only | Free |
| [Email verifier](https://apify.com/account56/email-verifier) | Required before any real send | About $1 per 1,000 |
| Google Maps, Luma events, Glassdoor | Neighbors, events, coffee complaints | Later experiments |

**Rules for data**

- LinkedIn is checked last, only for companies that already triggered something.
- Headcount runs stop at 60 people. That is enough to test the 25 and 40 cutoffs.
- No verified address, no email. Catch-all and unknown addresses go to a call first.
- Glassdoor is for ranking and is never mentioned in an email.
- LinkedIn data is scraped, which LinkedIn’s terms do not permit. John approves its use before real outreach.

## Path to production

Stages 1 to 4 need no approval, because they touch no real prospect and no live HubSpot record. Stages 5 and 6 need a written yes.

1. **Walking skeleton.** One test contact travels the whole path in the cloud, sent by a made-up company to inboxes we control, using a throwaway domain and a HubSpot test account. Moving to Brewbird later is a change of company profile and keys: trigger, email, reply, Slack card, call task, second email, booked meeting, deal. *Done when:* the loop runs end to end without help.
2. **New-office radar.** The permit, business-registration and lease feeds run daily and post matched Bay Area companies to Slack. *Done when:* a rep agrees that at least 7 of 10 are worth contacting.
3. **Real research, no sending.** The qualifier and contact finder run on 50 real accounts and are compared with a rep’s answers. *Done when:* they agree on at least 90% of qualified and disqualified calls.
4. **Writing and replies.** The writer and reply reader are scored on past replies. *Done when:* no unsubscribe is missed and most drafts need no edit. Then demo the full loop live.
5. **Live pilot.** 50 revivable lost deals plus every fresh new-office trigger, on warmed domains, with a human approving each email. *Done when:* two weeks pass with no broken rule and the numbers are compared with Henry’s 3.1% general and 6.1% new-hire rates.
6. **Scale what works.** Raise autonomy one action at a time, add triggers, and start the scoring model from logged outcomes.

## Cost of the proof

The first build runs on about $80 a month plus $39 for domains, because it needs no paid data. With every core data source on, expect roughly $190 to $340 a month. Production will cost more for extra inboxes and model usage, but should stay far below $10,000 a month.

| Item | Monthly | Basis |
| --- | --- | --- |
| Google Workspace, 2 inboxes | about $14 to $17 | After a free 14-day trial; Business Starter per user. Brewbird's sending is its own |
| LinkedIn data through Apify | $30 to $60 | Estimate for daily searches plus about 100 researched companies; a paid Apify plan is likely needed |
| Tavily | $0 to $30 | Free tier, then $30 |
| Email verification | about $1 | Up to 1,000 addresses |
| Hosting and Postgres | $10 to $25 | Estimate |
| Model usage | $30 to $100 | Estimate |
| Domains, 3 | $39 a year | $13 each |

The median closed-won deal is $11,179, so one extra win covers more than two years at these prices.

## Open decisions

**Needed before any real prospect gets an email**

- [ ] Manit: approve a HubSpot private app token and a dedicated owner for the agent. A read-only token was requested on Dec 21 and has no written answer.
- [ ] John, with Mickey and Manit: a short written yes to automated cold email once the demo is green. Distill runs under Mickey, so replacing it is his decision too.
- [ ] John or Mickey: Distill’s invoice, contract end date, contact list, and its own count of emails sent and meetings booked. HubSpot may be missing results, so get Distill’s numbers before calling it zero.
- [ ] Who controls getbrewbird.com and trybrewbird.com?
- [ ] Can Celoia and Distill share one suppression list with this system?
- [ ] How are booked meetings split between account executives? The written rule and recent practice differ.
- [ ] How is a channel-partner account marked in HubSpot, so it can be blocked?
- [ ] Is scraped LinkedIn data acceptable?

**Fix now, whatever happens with this project**

- [ ] Flag the 4 people who asked by reply to be removed, and check older replies for more.

**Calls made in this design, open to change**

- New offices and lost-deal revival come first; funding is a score, not a trigger.
- The January 4 launch accounts stay with the rep.
- Slack before WhatsApp.
- Every real email needs a click at first.
- Meetings are booked by offering times, not by sending a link.
