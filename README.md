# ALF: Brewbird's autonomous BDR

**ALF is one more BDR on the team. It just happens to be software.**

It has its own accounts, inboxes, memory and personality. All day it watches for the moment an office needs coffee, works out whether that office fits, finds the right person, and writes to them while the news is fresh. It answers the replies, books the meeting, builds the deal and hands your BDRs the calls worth making.

**The bet: be first when an office needs coffee.**

> **Where it stands (December 30, 2026).** The whole loop runs today, in the cloud, as a made-up company called Deskpour that emails only inboxes we own. This afternoon it wrote, got a reply, booked a real Google Meet and created the HubSpot deal. It has never contacted a real prospect or touched Brewbird's HubSpot. That takes your written yes.
>
> ✅ working live   🟡 built and tested, going live next   ⬜ designed, being built

---

## The whole machine

```mermaid
flowchart TB
    subgraph S["1 · SIGNALS: why this office, why now?"]
        direction LR
        S1["City permits and<br/>business filings"]
        S2["Lease and<br/>office news"]
        S3["New workplace hires,<br/>LinkedIn posts, job boards"]
        S4["Brewbird's own data:<br/>lost deals, champions,<br/>website visitors, tastings"]
    end
    subgraph R["2 · RESEARCH: is it worth it?"]
        direction LR
        R1["Allowed to<br/>contact them?"] --> R2["Right size,<br/>in the office?"] --> R3["Right person,<br/>verified email"]
    end
    subgraph O["3 · OUTREACH: like our best rep"]
        direction LR
        O1["Email led by<br/>the signal"] --> O2["Follow-ups and a<br/>second person"]
        O3["Ranked call list<br/>for the BDRs"]
    end
    subgraph C["4 · CONVERSATION"]
        direction LR
        C1["Reads every reply"] --> C2["Answers, or pings<br/>a BDR to call"] --> C3["Books the meeting"]
    end
    subgraph H["5 · HANDOFF"]
        direction LR
        H1["Invite, HubSpot deal,<br/>BDR credit, prep note"] --> H2["Reminders, reschedules,<br/>no-shows"]
    end
    M[("MEMORY<br/>who said what, when to<br/>come back, what works")]
    S --> R --> O --> C --> H
    C --> M
    H --> M
    M -- "comes back at the right time" --> O
```

Code makes the rules: timing, sending, opt-outs, HubSpot. AI makes the judgment calls: is this a real signal, who should we write to, what do they mean, what should we say. AI never sends an email or touches HubSpot by itself. That split is why ALF can run on its own without going off the rails.

---

## Why build it: what our own numbers say

From HubSpot, September to December 2026. Some samples are small, so read them as direction.

| What we found | The number | What ALF does about it |
| --- | --- | --- |
| A real reason beats a generic sequence | New-hire emails turned into deals **6.1%** of the time, the general sequence **3.1%** | Leads with a signal whenever there is one |
| New offices win | Came up in **12 of 28** won deals that had notes | Watches permits, filings and leases every day |
| The right title matters | Office and workplace managers were **147 of 400** booked contacts | Finds that person first |
| Named backups get dropped | **77** out-of-office replies named someone else. **13** ever got an email | Writes to every one |
| Good accounts sit untouched | **2,109** Bay Area companies with 25+ people have no owner. **317** are graded A or B | Works them, without taking anyone's accounts |
| A click means call now | Contacts who clicked got to a meeting or deal **21%** of the time, against **1.5%** with no clicks and few opens | Pings a BDR with the number |
| "Not now" often isn't a no | Some became meetings after a call within minutes | Pings a BDR first, then answers by itself |
| Lost deals can come back | **173 of 191** were lost for reasons that can change | Remembers why, and returns at the right time |

---

## 1. Where ALF gets its signals

One signal starts a conversation. **Two on the same company move it to the front of the line.** A new office that is also hiring an office manager beats either one alone.

| Source | What it catches | |
| --- | --- | --- |
| San Francisco building permits | Office build-outs, before anyone moves in | ✅ |
| San Francisco business registrations | New locations and move dates | ✅ |
| San José permits | South Bay offices | ✅ |
| Lease and real-estate news | Who signed, where, how big | ⬜ |
| LinkedIn: new workplace hires | A new office manager's first 90 days, when vendors get picked | ⬜ |
| LinkedIn: company and employee posts | "We're moving", "back in the office", "any coffee vendor recs?" | ⬜ |
| Job boards: Greenhouse, Lever, Ashby | Office manager openings, hiring waves, in-office days | ⬜ |
| Company news | New headquarters, return-to-office | ⬜ |
| More city permits: Palo Alto, Oakland, Berkeley, Mountain View, Sunnyvale and others | The rest of the Bay | ⬜ |
| SEC funding filings, layoff notices | Funding raises the score. Layoffs put outreach on hold | ⬜ |
| Events, "best places to work" lists, office reviews | Companies that care about the office | ⬜ |
| **Only Brewbird has these:** lost deals, champions who changed jobs, website visitors, tastings and installs nearby, contract end dates | The warmest leads there are | ⬜ after your approval |

In its first look, the permit radar read about 3,570 city records from 30 days and pulled out 326 possible offices. Among them: Adobe in San José ($13M), SK hynix ($5M) and PNC ($1.9M).

**Every source has to earn its place.** ALF tracks what each one costs and how many meetings it brings, and flags the ones to drop.

---

## 2. How it decides who's worth it

It checks the free things first and stops the moment a company is ruled out, so money only goes to good leads.

1. **Are we allowed?** Not a customer, open deal, partner, opted out or another rep's account. Checked again right before every send.
2. **Do they fit?** 25 or more people in the office, or 40 or more if hybrid, in the Bay Area. Over 250 there goes to a person, never a cold email.
3. **Who runs the office?** Office or workplace manager, then operations, facilities, executive assistant, then people team.
4. **Is the email real?** Every address is verified. If it can't be, it becomes a call.

**No fact without a source.** If ALF doesn't know, it says "confirm on the call". It doesn't guess.

*Status: ⬜ company size, contact finding and email checks are being built now.*

---

## 3. How it works an account

**It's persistent, like Henry.** Your four phases are the default sequence. When one door closes, it tries the next:

| What happened | ALF's next move |
| --- | --- |
| No answer after two emails | A second person there, with a different role |
| Out of office | Writes to the backup they named |
| Email bounced | Calls the front desk: "who handles office coffee?" |
| Wrong person, or they left | Finds who has the job now |
| Someone gave us a name | Starts that person, with the introduction |
| Everyone tried, no answer | Rests, then comes back in 90 to 120 days with a new reason |
| New signal while resting | Comes back early |

Never more than three people at a company at once. Never past an opt-out.

**It takes the lead in replies.** It learned from about 400 real answers that you and Henry sent. These are ALF's own, from today:

> **"Does it need a water line? We're on the 14th floor and plumbing is a nightmare."**
>
> No water line needed, so you can skip the plumbing nightmare. It can run off 5-gallon jugs with a pump, and all it needs is a standard outlet close by.
>
> Let's take 15 minutes on Google Meet to figure out the best spot for it on 14. Does Wednesday, January 6 at 10:00 AM PT or Thursday, January 7 at 2:00 PM PT work better? I'll send the invite.

> **"We already have a Jura and people love it. What makes this different?"**
>
> Jura's a good machine, so I get why people love it. The big difference is that ours comes with the work done: we install, maintain and restock it, and the beans rotate between local roasters, ground fresh for every cup. It can also sit right alongside the Jura.
>
> Does Wednesday, January 6 at 10:00 AM PT or Thursday, January 7 at 2:00 PM PT work for 15 minutes to set up a free tasting? I'll send the invite.

It never quotes prices, names customers or claims anything off the approved list. If someone asks whether it's a bot, it tells the truth.

**It keeps your callers busy.** Calls win as many meetings as email does, so half of ALF's job is a ranked call list: who, the number, why now, and what to say.

*Status: ✅ emails and follow-ups. 🟡 the new replies, next moves, call ranking and its own daily plan.*

---

## 4. Domains and inboxes: how the email lands

This is what separates a real outbound engine from a script that lands in spam.

- **Never from brewbird.com.** ALF sends from separate domains, so the company's main address is never at risk.
- **Rotation.** New people are spread across many inboxes. Each person always hears from the same one, in the same thread, and so does everyone at their company.
- **Slow warm-up.** At least 14 days before the first real email, then 5 new emails a day per inbox, 10, 20, and 30 at most.
- **Each inbox watches its own health.** It slows down at 1.5% bounces and stops at 2%. One bad inbox never takes down the others.
- **Spam checks.** A weekly test shows whether we land in the inbox or in spam. A blocklisted domain stops at once.
- **Built to grow.** Two inboxes per domain. Five domains is ten inboxes, or up to 300 new emails a day once warm. More volume means adding a domain, not rebuilding anything.

**Quality sets the number, not a quota.** If only six companies are worth writing to today, it writes to six.

*Status: ✅ two domains, two inboxes, rotation and daily limits. ⬜ warm-up schedule, health limits and spam tests.*

---

## 5. Booking and handoff

When someone picks a time, ALF checks the account executive's calendar, sends the Google Meet invite, confirms by email, creates the HubSpot deal and writes a prep note: the full story, everyone contacted, and what to ask.

Then it looks after the meeting. It sends a reminder the business day before, moves it when they ask, and rebooks no-shows.

**The credit always goes to a person.** The account's owner, or the next BDR in turn. ALF's part is tracked in its own field, so you see exactly what it brought in.

*Status: ✅ booking, deal and credit. 🟡 reminders, reschedules and no-shows.*

---

## 6. It remembers everything

Every rep loses notes. ALF doesn't. "Our Aramark contract ends in June" becomes a note back in the spring, with that reason. "We just switched machines" becomes a check-in four months later. If a new BDR picks up the account next year, the whole story is there.

It also learns how the team works. When someone rewrites its email, the next one sounds more like them. Each week it can show what's working, by signal, title and wording.

*Status: 🟡*

---

## 7. You just talk to it

**Claude is where you talk to ALF. Slack is where ALF taps you on the shoulder.**

| You say | ALF does |
| --- | --- |
| "What needs me?" | The one call or reply that matters most, with everything you need |
| "Who should I call first?" | The name, number, reason and what to say |
| "Make it warmer and send it" | Rewrites it, shows you, sends it |
| "Talked to Sam. Their contract ends in June." | Remembers, and comes back in the spring |
| "Booked him Thursday at 11" | Invite, deal and credit, done |
| "What did you do today?" | Everything, and why |
| "How are we doing?" | Meetings, replies and what's working, with real counts |

A morning message from a practice run with made-up companies:

> Morning. Call the front desk at Alder first: Hugo's email bounced.
> I'm starting 2 new companies today: Cedar and Beacon.
> Trying Ivy at Ember next. Eve isn't the right person.
> 2 calls are lined up, best first. Ask me for the list.
> Nothing needed from you.

*Status: 🟡 needs one sign-in setup.*

---

## What keeps it safe

- **Every action starts with a person's click.** Autonomy goes up one step at a time, only with your written yes.
- **An opt-out is permanent,** in any wording, and it has to reach HubSpot too before launch.
- **No double emails.** If ALF can't tell whether something was sent, it stops and asks.
- **It never disqualifies a company** or changes Lead Status, ICP grade or territory. It can suggest. A person decides.
- **One command stops everything.** Spending has daily limits.
- **Everything is on the record:** what it knew, what it decided, and why.

---

## Your Autonomous Revenue Engine

ALF is the core of your diagram: signal, outreach, reply, booking and handoff. The rest plugs in around it: ad pre-heat, retargeting, nurture and a scoring model. Every outcome is already being saved, so the scoring model will have real data to learn from.

---

## What it costs

About **$190 to $340 a month** for data, hosting and AI with every core source on. Brewbird volume adds more inboxes and AI use on top. The median won deal is **$11,179**, so one extra win covers more than two years at that price.

---

## The path to Brewbird

| Step | Done when | |
| --- | --- | --- |
| 1. The full loop on a made-up company | It runs from signal to booked meeting | ✅ |
| 2. The new-office radar | A rep says 7 of 10 leads are worth contacting | 🟡 |
| 3. Real research, no sending | It agrees with a rep on 90% of 50 real companies | ⬜ |
| 4. Replies you'd be happy to send | No opt-out missed, and most drafts need no edits | 🟡 |
| 5. **Live pilot** | Two weeks with no broken rule, measured against Henry's numbers | ⬜ your yes |
| 6. Scale what works | More autonomy, sources and inboxes, one step at a time | ⬜ |

**The pilot:** about 50 lost deals plus fresh new-office leads, at most 5 new people a day to start, and a person approving every email. It stops at once if a customer, partner or opted-out person gets an email, or anyone gets the same one twice.

## What it needs from you

1. **A yes to the pilot,** once the demo convinces you.
2. **LinkedIn data.** A third-party service reads public pages without using our accounts, but LinkedIn's terms don't allow scraping. Are we okay with that?
3. **Who takes the meetings.** How should ALF choose the account executive?
4. **HubSpot access** and its own owner, with Manit.
5. **The do-not-contact lists** from everyone else who emails for us, so nobody hears from us twice.

---

*Built by Rasheed Samady. The full design is in [`docs/design.md`](docs/design.md).*
