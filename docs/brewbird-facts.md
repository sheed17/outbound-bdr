# Brewbird facts from the BDR Manager bot

These are the bot’s answers from Dec 27, 2026, rounds 1 to 4, organized for building. The bot labeled most items confirmed from HubSpot, Slack, Drive, Gmail or Calendar; guesses and unknowns are marked. Nothing here has been checked independently. Henry’s playbook (round 5) is in the design tab. The word-for-word originals are in the BDR Manager chat in Grok.

## Round 1: HubSpot and the process

**Portal:** 40006815, app-na2.hubspot.com. Sales Hub Enterprise and Service Hub Professional. Sequences (28) and workflows (81) are in use. Webhook use and private-app approval: unknown.

### Company fields

| Field | Values and rules |
| --- | --- |
| hs\_lead\_status | NEW, OPEN, IN\_PROGRESS, OPEN\_DEAL, UNQUALIFIED, ATTEMPTED\_TO\_CONTACT, CONNECTED, BAD\_TIMING, Client, DQ |
| lifecyclestage | subscriber, lead, marketingqualifiedlead, salesqualifiedlead, opportunity, customer, evangelist, other. Stop if opportunity or customer |
| number\_of\_in\_office\_employees | Number, editable by BDRs |
| office\_work\_status | Remote, Hybrid, Office Fulltime. Editable by BDRs |
| sf\_bay\_headcount, bay\_office\_headcount, sf\_verified\_date, office\_footprint, numberofemployees | Enrichment values |
| icp\_grade (A, B, C, D, F), icp\_score | RevOps only, never overwrite |
| icp\_industry\_category, hs\_ideal\_customer\_profile | Text; tier\_1 to tier\_3 |
| dq\_reason | low\_headcount, wrong\_geo, poor\_icp\_fit, other |
| territory | Bay Area - SF, Bay Area - Pennisula (misspelled in HubSpot; must be matched exactly), East Bay, South Bay, North Bay, Seattle, Los Angeles, New York. Automatic, never overwrite |
| hubspot\_owner\_id, hubspot\_owner\_assigneddate | Owner |
| num\_contacted\_notes, notes\_last\_contacted, notes\_next\_activity\_date | Blank or 0 touches means untouched |
| revops\_\* | bdr\_seat, bdr\_slate, assign\_tranche, assigned\_date, dq\_date, dq\_owner, first\_contacted\_owner, first\_contacted\_date, sourced\_date, hold |
| enrichment\_source, rb2b\_source, proposed\_bdr | apollo, waterfall, rep, celoia; true or false; Cooper, Henry |

There is no check-back date field. Follow-ups live in tasks and notes.

### Contact fields

- hs\_lead\_status and lifecyclestage, same values as company
- hs\_buying\_role: BLOCKER, BUDGET\_HOLDER, CHAMPION, DECISION\_MAKER, END\_USER, EXECUTIVE\_SPONSOR, INFLUENCER, LEGAL\_AND\_COMPLIANCE, OTHER
- lead\_source, required on create: Celoia, Customer Referral, Employee Referral, Event, Import, Network Referral, Prozan Strategies, Tasting Pop-Up, Trade Show, Website, Field, Linkedin/Apollo, RB2B
- hubspot\_owner\_id, firstname, lastname, email, jobtitle, phone, mobilephone, icp\_grade, icp\_score, apollo\_email\_status, enrichment\_source
- Sequences: hs\_sequences\_is\_enrolled, hs\_sequences\_enrolled\_count, hs\_latest\_sequence\_enrolled, hs\_latest\_sequence\_enrolled\_date, hs\_latest\_sequence\_ended\_date
- Coffee: nfc\_current\_coffee (carafe, pods, cafe, good), revops\_stop\_current\_setup, revops\_stop\_followup\_status (queued, missing\_photo, missing\_owner, sent)

### Lead Status meanings

- **NEW:** untouched, start here.
- **IN\_PROGRESS:** being worked, no open deal. Set automatically.
- **OPEN\_DEAL:** account executive has it. Set automatically. Never cold prospect.
- **Client:** customer. Never prospect.
- **DQ:** does not fit. Set by a BDR with a reason and note; removes the company from every list for 6 months. “Not interested” is not a DQ.
- **UNQUALIFIED:** set by RevOps. Leave alone.
- **Others:** no documented meaning.

### Deals

- **New Sales Pipeline, 1447785161:** Discovery 2326059719, Demo 2501295818, Onsite Tasting 4364737254, Proposal 2326059721, Contracting 4105018042, Closed Won 2326059724, Closed Lost 2326059725.
- **Contract Remediation, 2825328356:** Contract needed 4804813531, Contract sent 4804813532, No contract or removed 4804813533.
- **Created by** the BDR who booked, right after the call. Order: log the call as Meeting Scheduled, check no open deal exists for that office, update in-office headcount and work status, create the deal from the contact record, assign the account executive, then book the meeting from the contact record.
- **Required in the screen:** contact, deal\_source, dealname, pipeline, dealstage. Others may exist: unknown.
- **Filled in practice:** dealname as “Company - City, Mon YYYY”; pipeline 1447785161; dealstage 2326059719; deal\_source BDR; dealtype Direct Pay or Channel Pay; bdr; hubspot\_owner\_id (account executive); number\_of\_brewers (default 1); closedate (last day of the booking month); demo\_notes (6-part General Sales Notes); hs\_next\_step as “INIT M/D - single next action”, under 100 characters.
- **deal\_source values:** Additional Units - Inbound, Additional Units - Outbound, AE, BDR, Celoia, Channel Partner, Consultant, Referral, Employee Referral, Event, Expansion, Rivian, Inbound.
- **amount** is automatic: brewers times $7,000 direct or $5,000 channel. Never type it.
- **Other fields:** current\_coffee\_program, qualification\_status, office\_headcount, expected\_headcount, closed\_won\_substatus (Pilot, Install), hs\_priority, machine\_quantity.
- Deals idle for 30 days get a warning, then close as lost 7 days later.

### Team

| Role | People and HubSpot owner IDs |
| --- | --- |
| BDRs (team 535681128) | Rasheed Samady 172155994, Lana Bolz 172155995, Aditi Bongu 172155996, Cooper Feldman 168798782, Ethan Holtzman 173798554 |
| Deal owners in December | Jordan Wright 86069325 (12 of 30), Henry Lai 164334410 (11), John Ellis, VP Sales, 168518303 (4), Daniel Kim 168881862 (2), Forrest Singletary 440154146 (1) |
| RevOps | Manit Sripadam 168518313 |

- RevOps sources, enriches and assigns accounts, about 200 per BDR. New BDRs start on Chopping Wood 1 and 2, 100 accounts each, then list 717, view 359091066.
- **Which account executive gets the meeting:** the written rule is Jordan under 500 employees and Daniel over 500. In practice BDRs book both Jordan and Henry. The real rule is unknown.

### Outreach steps

1. **Phase 0, day 1:** call first if the contact or fit is unknown.
2. **Phase 1, day 1:** no answer, send the Phase 1 email, no links. Task “PST - Phase 2 - Call” 3 business days out.
3. **Phase 2, 3 business days later:** call, voicemail on call 2 or 3, then the Phase 2 email and another task.
4. **Phase 3, 3 business days later:** call, then the Phase 3 email.
5. **Phase 4:** template exists; timing unknown.

Call within the hour on a reply, a demo request, or 3 or more opens or a click. After 3 to 4 touches with no signal, move on. When to recycle an account: unknown.

### Call outcomes

| Outcome | ID | Next step |
| --- | --- | --- |
| Connected | f240bbac-87c9-4f6e-bf70-924b57d47db7 | Notes, task if agreed |
| Connected - Follow Up | 8d60dcfd-4213-4069-9079-ead6325b8b7a | Task on the agreed date |
| Connected - No Action | 51f33770-3df8-460e-9562-c371543b90fd | Notes only |
| Connected - Reception | 00988472-08d9-4162-aa50-823c9310ac76 | Record the name given, continue |
| Meeting Scheduled | 9d6a6b91-18c2-4ab1-88cb-9f2dd07e73f2 | Booking steps, then Template 5 |
| No answer | 73a0d17f-1163-4015-bdd5-ec830791da20 | Next email, task in 3 business days |
| Busy | 9d9162e7-6cf3-4944-bf63-4dff82258764 | Same |
| Left voicemail | b2cf5968-551e-4856-9783-52b3da59a7d0 | Same |
| Left live message | a4c4c377-d246-4b32-a13b-75a56a4cd0ff | Same |
| Wrong number | 17b47fee-58de-441e-a44c-c6300d46f273 | Try the main line; RevOps re-enriches |
| Do not call | 78f27265-6449-4457-8e5b-fe3aea36b20d | Stop; RevOps suppresses |
| Left company | c33abddf-71a5-41bc-8a1b-83df28120a81 | Stop; RevOps replaces |

Call type (hs\_activity\_type) must be Prospecting on cold calls.

### Meetings

- Booked inside HubSpot from the contact record; the BDR is organizer and the prospect and account executive are invited.
- 30 minutes on Google Meet. Type Discovery Meeting. Title “\[Company\] | BrewBird”.
- Tastings are 30 minutes and usually come after Discovery.
- Afterwards the outcome is set to Completed, Rescheduled, No Show or Canceled.
- Rasheed has no HubSpot meeting link; Henry has one in his signature. Calendly is not used.

## Round 2: triggers

### Feeds running today

| Feed | How often | Yield |
| --- | --- | --- |
| RB2B website visitors, #rb2b plus HubSpot tasks for grade A/B in the Bay Area, Seattle and LA | Real time; task due same day | 3 to 9 usable tasks a week team-wide; 0 to 5 Bay Area companies a week |
| Email opens (3 or more) and clicks | Weekdays 5 AM | 196 tasks in all, 99 in the week of Dec 21, 95 of those not started |
| Rivian tasting stops, #give-the-bird and a HubSpot form | Each stop | Launched Dec 18 to 21; sends Mickey’s follow-up automatically |
| Website demo requests | Real time | 12 deals in total |
| #bell deals and wins | Real time | About 25 events a week |
| New account assignments from RevOps | In batches | Dec 22 topped BDRs up to about 200 accounts |
| Celoia outbound | Unknown | 14 deals: 2 won, 7 lost, 5 open |
| Rasheed’s bot: leases, funding, office hires | Mondays 9 AM | 5 to 6 items a week |
| Rasheed’s bot: champion job changes | Tuesdays 10 AM | 1 usable on Dec 22 |
| Rasheed’s bot: contract renewals | Wednesdays 9 AM | 1 on Dec 23 |
| Rasheed’s bot: gone quiet and lost deals | Weekdays 7:30 AM | 10 due on Dec 24 |
| Rasheed’s bot: tasting watcher on #bell | Continuous | 0, because tastings are not posted there |

HubSpot’s own buyer-intent signals could not be read. No permit feed runs on a schedule.

### What came before a yes

Counted from deals with notes: 28 of 99 won, 86 of 156 open. A deal can count more than once.

| Signal | Won | Open |
| --- | --- | --- |
| Unhappy with current coffee | 13 | 49 |
| Had tried BrewBird | 12 | 55 |
| New office, move or expansion | 12 | 28 |
| Return to office or growing headcount | 6 | 28 |
| Coffee contract ending | 6 | 9 |
| Recent funding | 3 | 4 |
| Named referral or former champion | 1 | 8 |
| New office manager | 0 | 1 |

- **Won deals by source (47 of 99 filled in):** AE 10, Channel Partner 10, BDR 9, Employee Referral 4, Expansion 4, Celoia 2, Event 2, Inbound 2, Consultant 2, Referral 1, Additional Units 1.
- **Open deals by source (134 of 156):** BDR 69, AE 16, Channel Partner 10, Employee Referral 9, Event 9, Inbound 5, Celoia 5, Additional Units - Inbound 3, Consultant 3, Expansion 2, Referral 2, Additional Units - Outbound 1.
- **The bot’s ranking, best first:** new office, office move, champion job change, contract ending, neighbor tasting, lost-deal revival, return to office, new office manager, headcount growth, workplace job post, funding.

### Who to contact and what to say

The top rows of this table (new office, champion move) were not captured.

- **Neighbor tasting:** office or workplace manager, EA or reception. Name the street or building and offer to bring cups by.
- **Lost deal:** the original champion plus one new workplace contact. Refer to the earlier timing or price issue.
- **Return to office, headcount growth:** head of workplace, office manager, people team. Ask how the current setup handles the volume.
- **New office manager or EA:** the new hire. A short welcome.

### Speed

The target is a call within the hour on replies and demo requests. Actual speed is not measured, and there is no proof in the data that speed raises bookings.

### Accounts that could be revived

- **Lost deals:** 191, of which 173 were lost for revivable reasons. Age: under 30 days 48, 30 to 90 days 40, 90 to 180 days 86, over 180 days 17.
- **Lost reasons:** Unresponsive 81, Timing 34, Price 32, Low Priority 28, Not a Fit 14, Competitor 8, Product Gap 7, Lost Champion 5, Geo Not Served 3, RFP/Contract 3.
- **Stale over 30 days, no deal:** 1,778, of which 838 are Bay Area. Over 60 days: 1,130.
- **Three or more touches, no deal:** 2,593, of which 1,728 are Bay Area.
- **Untouched NEW:** 14,209, of which 3,298 are Bay Area.
- **DQ or unqualified in the Bay Area:** 1,893.

### Current coffee and competitors

Mentions across 446 deals: Nespresso 36 (5 won, 17 lost), drip or airpots 28 (4, 9), traditional office-coffee vendors 27 (2, 14), Keurig 23 (3, 9), Crafty 11 (3, 5), Equator 10 (2, 1), Canteen 9 (0, 3), Verve 9 (1, 2), Bevi 8 (1, 2), Sightglass 8 (2, 2), Aramark 7 (0, 3), Starbucks 6, Jura 5, Ritual 5, Peet’s 4, Blue Bottle 4, Compass group 4, Philz 3. current\_coffee\_program is filled on 2 of 446. Competitor contract end dates are not stored anywhere.

### Noise

Unfiltered RB2B visits (23 of 43 outside the Bay Area), the 3-open rule, and the #bell tasting watcher.

## Round 3: emails, replies and the offer

### John Ellis templates

Typos are in the live versions.

**Phase 1.** Subject: \[Company\], BrewBird Coffee

> Hey \[First Name\], BrewBird helps elevate the office experience with café quality coffee from local roasters, ground fresh in 60 seconds. Would love to chat for 10-15 minutes to learn more about you current coffee offering.
>
> Open to a quick chat?

**Phase 2.** Subject: Re: \[Company\], BrewBird Coffee

> Hey \[First Name\], wanted to make sure this didn’t get flagged to spam.

**Phase 3.** Same subject

> Hey \[First Name\], wanted to share a bit more about BrewBird. Our patented roaster gives your employees a barista-quality coffee in 60 seconds without leaving the office. It offers your team the highest quality coffee from their favorite local roasters while giving you the lowest maintenance program available.
>
> Any opposition to sharing more about the office’s current coffee offering?

**Phase 4.** Same subject

> Hi \[First Name\], certainly don’t want to make myself a pest. BrewBird helps companies leverage coffee as way to elevate their in-office experience. If you consider coffee a perk, or would like to explore options to improve your current offering, I’d love to connect.

**Template 5, meeting confirmation.** Subject: Meeting Today BrewBird

> Hey \[First Name\],
>
> Looking forward to connecting today at \[Time\] PT to learn more about your current coffee setup and introduce you to BrewBird!
>
> I’ve also looped in my colleague \[AE First Name\], our product expert, who can walk you through the brewer, answer any questions, and explore setting up a complimentary tasting for your team.
>
> As promised, I’ve attached some photos of our brewer.
>
> Excited to chat shortly!

### Henry’s main sequence (643279565)

Nine steps, about 3 to 7 days apart.

1. **\[Company\] x BrewBird.** Personal line, such as “Saw you oversee facilities at \[Company\].” Then: “BrewBird brings specialty coffee from the world’s best roasters straight into the workplace, with sleek, one-touch brewers that freshly grind and brew every cup to order. I’d love to explore how we could elevate your office coffee. Worth a quick chat this week?”
2. **Same subject.** “Just wanted to follow up here. Curious how the coffee setup is currently running at \[Company\]. Worth a quick chat sometime this week?”
3. **Return-to-office angle.** “One thing we keep hearing from office folks right now: getting people genuinely excited to come into the office is harder than ever. BrewBird was built for this moment. One press. Café-quality coffee in 60 seconds.”
4. **F&B Program.** Stale coffee and a Nespresso or Keurig nobody is excited about “works, but it doesn’t move the needle on culture.” Whole beans, compostable pods, install, restocking and maintenance handled.
5. **BrewBird for \[Company\].** Roasters such as Sightglass, Verve and Equator, with a roaster link and a tasting link.
6. **Same subject.** Office coffee gets messy: many vendors, uneven quality, restocking. BrewBird simplifies it.
7. **Same subject.** Four bullets: better coffee, less overhead, elevated experience, zero waste. Tasting link.
8. **Same subject.** Customers Gilead, Meta and Palo Alto Networks, plus quotes from Verve and Sightglass.
9. **Last note.** “I’ll make this my last note so I don’t become that coffee email in your inbox.” Offers a free tasting.

### Henry’s new-hire sequence (667030228)

Subject on every step: \[Company\] x \[First Name\].

1. **Day 0.** Congratulations on the new role, how is coffee handled today, customers Meta, LinkedIn and Gap. “Would you be open to a quick chat \[Day 1\] or \[Day 2\]?”
2. **Day 2.** How is the setup running, “and if anything feels like it could use a refresh.”
3. **Day 7.** Rotating local roasters, with a link.
4. **Day 14.** Getting teams excited to come back in.
5. **Day 23.** Compostable pods, no plastic, never stale. Booking link.
6. **Day 29.** “Here’s my simplest ask yet: let me bring some coffee by for your team.”
7. **Day 37.** “The first 90 days in a new role is when most vendor decisions get made.”
8. **Day 43.** “If now isn’t the right time, I’m happy to check back in a few months.”

Other sequences: One-Off / High Touch, General Email, New Funding, Call Sequence, Seattle, Pop Ups.

### Results, Sep 28 to Dec 27

| Sequence | Enrolled | Replied | Deals |
| --- | --- | --- | --- |
| Main Sequence #1 | 263 | 23.6% | 11 (4.2%) |
| New Job Change | 75 | 22 (29.3%) | 6 (8.0%) |
| All HubSpot sequences | 480 | Unknown | Unknown |

Emails sent in 90 days: Henry 3,853, Cooper 3,055, John 556, Rasheed 442, Lana 750 or more. Bounce rates on one-to-one emails are not recorded.

### Replies that worked best

- **Meeting ask (29):** send the calendar invite straight away and confirm warmly.
- **Question (43):** short answer, one-pager attached, one routing question: “Do you happen to oversee the Bay Area office as well?”
- **Objection (13):** for timing, set a placeholder or task for the month they named. Fully remote: disqualify honestly.
- **Referral (24):** reply-all with thanks, referrer to BCC, two concrete times for the new person.
- **Out of office (21):** do not reply. Email the named backup, and set a task 1 to 2 business days after the return.
- **Not interested (6):** soft no gets the free pop-up offer; firm no gets a brief thanks and a stop.
- **Unsubscribe (4):** confirm briefly or honor silently, mark opted out, never email again. No written process exists.
- **Wrong person (2):** stop, then find the current office lead.

### Approved product facts

- **Pricing is for account executives only.** Published direct pricing: 1 year at $199 a month per machine plus $1.99 a pod; 2 years at $99 a month plus $1.89 a pod. Distributor pricing is confidential.
- **Terms:** 12 or 24 months. Cancellation, minimums and pilot terms: unknown. BDRs may not offer pilots.
- **Water:** standard 1/4-inch cold line, or 5-gallon jugs with a pump, about 50 cups a jug.
- **Power:** standard 110 to 120V outlet within 2 meters. No Wi-Fi needed; it uses cellular.
- **Size:** 8 in wide, 24 in deep, 20 in high, 40 lb. The 72-pod display is 16 in wide.
- **Install:** photo site check, install day, first cup. Standard lead time unknown.
- **Coffee:** 17 or more roasters, 93 rotating coffees, compostable whole-bean pods, about 60 seconds a cup.
- **Roasters:** Equator, Verve, Cat & Cloud, Andytown, Sightglass, Ritual, Four Barrel, Coffee Manufactory, Mother Tongue, RedBay, Academic, Chromatic, Black Oak, Counter Culture, Stamp Act, Caffe Vita, Black & White.
- **Service:** included, 24-hour business-day response, automatic pod restocking, works alongside Aramark, Canteen or Crafty.
- **Free tasting:** about 30 minutes on site, or a Rivian pop-up at the curb.

### Never in an email

Pricing, savings, discounts or pilots. Links in cold email. Customers or open deals. Unapproved product claims or plumbing guarantees. Hype, emojis, em dashes, “Hope this finds you well”, “Happy to answer any questions”. Maximum three short sentences plus the ask. No sending without human approval.

### Titles

| Title | Booked (400) | Replied (300) | Contacted, no deal (300) |
| --- | --- | --- | --- |
| Office or workplace manager | 147 | 46 | 6 |
| Executive, founder, VP, director | 48 | 29 | 22 |
| Operations | 42 | 24 | 13 |
| Facilities, real estate | 27 | 17 | 4 |
| EA, chief of staff, admin | 23 | 27 | 15 |
| People, HR, culture | 19 | 17 | 13 |
| Engineering, sales, marketing, legal | 8 | 7 | 13 |
| Events, reception | 4 | 6 | 4 |
| Procurement, finance | 3 | 5 | 3 |
| Other | 50 | 42 | 35 |
| No title | 29 | 80 | 172 |

### Booked against dead accounts

|  | Booked (398) | Dead after 3+ touches (300) | Disqualified (300) |
| --- | --- | --- | --- |
| In-office employees, median | 59 | 31 | 23 |
| Total employees, median | 350 | 73 | 86 |
| Hybrid share, where known | 55% | 27% | 22% |
| Remote share, where known | under 1% | 0% | 25% |
| SF plus Peninsula | 63% | 25% | 14% |

### Deal numbers

- **Size:** median won $11,179, average $12,912, median 2 brewers.
- **Win rate:** 34.1% overall. Channel Partner 83.3%, AE 55.6%, Employee Referral 44.4%, Inbound 28.6%, Celoia 22.2%, BDR 17.3%.
- **Speed:** contact created to deal, median 3.2 days (a proxy). Deal to close, median 36.2 days.

### Opt-outs

Replies go to each rep’s inbox. HubSpot fields: hs\_email\_optout (22 contacts), prospecting\_exclusion (5,357), hs\_email\_quarantined (4). Nothing flags a reply automatically. The bot’s advice is to write both hs\_email\_optout and prospecting\_exclusion.

## Round 4: production

### January launch plan

- Starts Monday, January 4, 2027, 8 AM PT. Goal: 30 booked meetings in January.
- Covers 163 qualified companies Rasheed owns (143 in list 1317) plus 22 to verify by call.
- Of 169 active launch accounts, 29 have Phase 1 emails scheduled for Jan 4 with calls on Jan 7, 102 already got Phase 1, 16 are ready for Phase 1, 20 are unowned, other-owned or disqualified, and 2 are on hold for teammates.
- RevOps refreshed “My Bay Area call list” for every BDR.
- The Grok bot template and a read-only MCP server (sheed17/brewbirdMCP, PR #3) await Manit’s sign-off. Tools: lookup\_account, list\_owned\_accounts, find\_nearby\_accounts, search\_bay\_area\_signals.

### Email setup

- **brewbird.com:** Google Workspace, strict SPF, DMARC quarantine. All 50 of the last 50 outbound emails came from it.
- **getbrewbird.com and trybrewbird.com:** Google Workspace, SPF, DMARC reject, reports go to cam@ on each domain. Who runs them and how much they send: unknown.
- **brewbirdcoffee.com:** exists, no mail set up.
- **Outside senders:** Distill (rotation), Celoia (reads the Rivian calendar), YAMM mentioned Nov 20. Instantly and Smartlead: not seen.
- **Bounces:** true rate unknown. 366 contacts are flagged left\_company from bounces and calls.

### Tools

| Tool | Owner | Limits | API |
| --- | --- | --- | --- |
| HubSpot | Manit; Clara Hodnett for licenses | 81 workflows | Yes, needs an admin token |
| Apollo | Manit | 36,120 of 36,125 lead credits used, resets Jan 2; direct dials 26,702 of 35,000 | Yes |
| Clay | Manit | Unknown | Yes |
| RB2B Pro | John, Manit | 235 of 1,250 credits used | Yes |
| Slack | Interlaced.io (IT) | Unknown | Yes |
| Google Workspace | Interlaced.io | Unknown | Yes |
| Claude | John, Manit | Unknown | Yes |
| Distill | Mickey, Bobby Dunn, Manit | Unknown | Unknown |
| Celoia | Manit, John | Unknown | Unknown |
| Gordon | John | Unknown | Unknown |
| Granola | Account executives | Unknown | Unknown |

### Approvals as of Dec 27

- **HubSpot token:** Manit. Asked Dec 21, answer was “let me get back to you”, then two calls with nothing written.
- **Sending domains:** Mickey or John, with Interlaced.io (the bot’s guess).
- **Automated sending:** John, Manit and Mickey. Rivian follow-ups already send automatically; no autonomous cold email has been approved.
- **Spending:** John for sales tools, Clara for HubSpot, Mickey for larger amounts (partly a guess).

### What RevOps already automates

- **Location:** Geo guard 5491475148, Territory 5041402581, city cleanup 5491474113 to 5505049324.
- **Enrichment through Clay:** city and state 5037295317, titles 5214621375, Bay Area headcount 5365578434. Wrong number 5362751216, bounce screening 5365552878.
- **Scoring:** 5090574061 and 5090561760. A is 90 or more, B 75, C 55, D 40, F below 40. Copied to contacts by 5064767204. Market segment 5165050607.
- **Assignment:** 5590020852 gives list 675 (Bay Area A and B, 50 to 500 employees) to BDRs. 5362753218 syncs owners. 5362751224 recirculates list 533 after 30 idle days. 5717107433 stamps first contact.
- **Suppression, must be obeyed:** prospecting exclusion 4552613625 and 4552615661, contact gate 5362751222 (3,107 contacts), call screening 5365579479, DQ hold 5421056701 and 5362751215.
- **Events:** three RB2B workflows (5741297371, 5748650721, 5748650722), five Rivian workflows, pit-stop booking 5627741904. Rivian follow-up sending is 5651211980.

### Accounts the agent could own

- **Active books, off limits:** Rasheed 378, Lana 477, Aditi 427, Cooper 410, Ethan 475, Henry 548, John 128. Manit’s holding pool has 3,769.
- **Lost deals over 90 days old:** 84 from 90 to 180 days plus 17 older.
- **Untouched Bay Area, unowned or held by Manit:** 2,750, of which 142 are A or B and go to BDRs. That leaves 2,608.
- **Stale Bay Area:** 838, if RevOps routes them to the agent.

### What leadership wants and fears

- **Wants:** leads near Rivian stops “within a few square blocks”; more output per BDR from AI; fast, clean attribution; a customer advocate at half of the 95 customers by Jan 8.
- **Fears:** contacting customers or channel-partner accounts directly (“please don’t go direct”); wrong DQs, which hide a company for 6 months; growing tool costs; mass email hurting deliverability.

### Data problems

Across 21,513 companies and 52,261 contacts:

| Problem | Count | Share |
| --- | --- | --- |
| Blank work status | 19,972 | 92.8% |
| Blank in-office headcount | 19,366 | 90.0% |
| Blank owner | 12,514 | 58.2% |
| Blank territory | 10,226 | 47.5% |
| Blank address | 3,132 | 14.6% |
| Blank domain | 327 | 1.5% |
| Bay Area company with a non-California state | 138 of 8,215 | 1.7% |
| Contact without email verification status | 51,857 | 99.2% |
| Contact without email | 5,905 | 11.3% |
| Contact without title | 3,787 | 7.2% |
| Contact failed RevOps gate | 3,107 | 5.9% |

sf\_bay\_headcount is filled on 1,575 companies (7.3%).

### Where customers and tastings are

- **Customers:** 95 with status Client, 92 with addresses; 74 in the Bay Area, 72 with addresses. lifecyclestage customer returns 107, so check both.
- **Installs:** custom object p40006815\_brewer\_placements, 291 records with active, install\_date, pilot\_length, pilot\_expiration and location\_descriptor.
- **New installs:** Slack #install-announcements and #ready-for-install.
- **Rivian stops:** shared Google Calendar “Rivian Stops”, exact addresses in the location field.
- **BeviMobile stops:** public schedule at getbevitour.co.
- **Tastings:** no single calendar. Look at deals in Onsite Tasting and the account executives’ calendars.

### The bot’s five new trigger ideas

1. Same building: an install or stop is happening upstairs, 48 to 72 hours ahead.
2. Office build-out permits in San Francisco and San José. PR #3 already connects both.
3. New neighbor: an email 7 days after a direct install nearby.
4. Mining out-of-office backups, referrals and “check back in X months”.
5. Lost deals at 90 to 180 days, matched to the lost reason and the Dec 9 pod price cut.

### Questions the bot said were missing

1. How do Distill, Celoia and the two extra domains fit in, and do their sends reach HubSpot?
2. How are Apollo’s credits and unverified emails handled?
3. Who owns live replies, partner routing and opt-outs?
4. Who controls access, daily caps and the kill switch?
