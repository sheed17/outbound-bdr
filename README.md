# ALF

**ALF is one more BDR on the team. It just happens to be software.**

It has its own accounts, its own inboxes and its own memory. Every workday it finds companies with a reason to buy, writes to the right person, follows up, answers replies and books the meeting on the account executive's calendar. When a human would do better, it hands a BDR the phone number, the reason to call and what to say.

You can also just talk to it.

> **Where it stands (December 30, 2026):** ALF works today, end to end, as a made-up coffee company called Deskpour. It emails only test inboxes we own. It has never contacted a real prospect, and it isn't connected to Brewbird's HubSpot. That takes your written yes.

---

## What a day looks like

```mermaid
flowchart LR
    A["Finds a reason<br/>new office, new workplace hire,<br/>contract ending"] --> B["Checks the fit<br/>right size, right area,<br/>nobody already on it"]
    B --> C["Writes to the<br/>right person"]
    C --> D{"They reply?"}
    D -- "Yes, let's talk" --> E["Books it: calendar invite,<br/>HubSpot deal, credit to a BDR"]
    D -- "Not right now" --> F["Pings a BDR to call.<br/>Answers by itself after 30 minutes<br/>if nobody can"]
    D -- "Silence" --> G["Follows up, then tries<br/>someone else there"]
    D -- "Stop" --> H["Never emails them again"]
    E --> I["Reminds them the day before.<br/>Rebooks no-shows"]
    F --> J["Remembers why, and comes<br/>back when the time is right"]
    G --> J
```

**This is the morning message from a practice run with made-up companies:**

> Morning. Call the front desk at Alder first: Hugo's email bounced.
> I'm starting 2 new companies today: Cedar and Beacon.
> Trying Ivy at Ember next. Eve isn't the right person.
> 2 calls are lined up, best first. Ask me for the list.
> Nothing needed from you.

---

## How it writes

ALF learned from about 400 real replies that you and Henry sent. Your phases are its default sequence. It answers the question first, keeps it short and always takes the next step itself.

These are real ALF answers from today's test:

> **"Does it need a water line? We're on the 14th floor and plumbing is a nightmare."**
>
> No water line needed, so you can skip the plumbing nightmare. It can run off 5-gallon jugs with a pump, and all it needs is a standard outlet close by.
>
> Let's take 15 minutes on Google Meet to figure out the best spot for it on 14. Does Wednesday, January 6 at 10:00 AM PT or Thursday, January 7 at 2:00 PM PT work better? I'll send the invite.

> **"We're locked in with Aramark for now."**
>
> Makes sense, no point fighting a contract. We can also work alongside an existing coffee vendor, so nothing with Aramark would have to change if the team ever wants something fresher.
>
> When does the contract come up? I'll reach out a couple of months before, so you have something to compare it with.

It never quotes a price, names a customer, or says something about the product that isn't on the approved list. If someone asks whether it's a bot, it tells the truth.

When someone on the team rewrites an ALF email, ALF learns from the change.

---

## Working with it

**Claude is where you talk to ALF. Slack is where ALF taps you on the shoulder.**

| You say | ALF does |
| --- | --- |
| "What needs me?" | Gives you the one call or reply that matters most, with everything you need |
| "Who should I call first?" | Names them, with the number, the reason and what to say |
| "Make it warmer and send it" | Rewrites the reply, shows you, then sends it |
| "Talked to Sam. Their contract ends in June." | Saves it, and comes back in the spring |
| "Booked him for Thursday at 11" | Sends the invite, creates the deal and closes the task |
| "How are we doing this week?" | Meetings, replies and what's working, with real counts |

ALF keeps Slack quiet. It posts when someone replies, a call is worth making now, or a meeting gets booked.

---

## Who gets the credit

**A person, always.** Every deal ALF books names a BDR: whoever owns the account, or the next BDR in turn. ALF's part is tracked in its own field, so you can see exactly what it brought in without taking anything from the team.

---

## How it fits your Autonomous Revenue Engine

ALF is the middle of your diagram: trigger, outreach, reply, booking and handoff. Ad pre-heat, retargeting, nurture and lead scoring can plug in around it later.

---

## What's done and what's next

| | Piece | Status |
| --- | --- | --- |
| ✅ | Write, send and follow up from its own inboxes | Working live, on test inboxes |
| ✅ | Read a reply and know what it means | Working live. 54 of 54 on our practice test |
| ✅ | Book the meeting: invite, reply, HubSpot deal, BDR credit | Worked live today |
| ✅ | Take no for an answer | Working live for "not interested". The opt-out gets its live test next |
| 🟡 | Better replies, memory, comebacks, reminders, reschedules and no-shows | Built and tested. Going live next |
| 🟡 | Runs its own day and calls out who to phone | Built and tested. Going live next |
| 🟡 | Talk to it in Claude | Built. Needs one sign-in setup |
| 🟡 | Spot new offices from city permits and business filings | Finds them today. Checking the details comes next |
| ⬜ | Spot new workplace hires, check company size, find the right person | Being built |
| ⬜ | Move to Brewbird | Waits for your approval |

---

## What keeps it safe

- **Nothing goes to a real prospect until you say so in writing.** After that, a person still approves every email until you decide otherwise.
- **An opt-out is permanent.** No setting or person can undo it by accident.
- **It stays off other people's accounts:** customers, open deals, reps' active accounts and channel partners. This check has to be finished before it goes live.
- **It never sends from brewbird.com,** so our main domain's reputation isn't at risk.
- **It won't guess.** If it isn't sure what someone meant, or whether an email went out, it stops and asks a person.
- **Anyone can pause it** with one message. Spending has daily limits.
- **It never disqualifies a company.** It can suggest it. A person decides.

---

## What it needs from you

1. **A yes to a small pilot.** Suggested: about 50 older lost deals plus fresh new-office leads, at most 5 new people a day, with a person approving every email.
2. **Who takes the meetings.** How should ALF choose the account executive?
3. **A decision on LinkedIn data.** Spotting new hires uses a third-party service that reads public LinkedIn pages. It doesn't use our accounts, but LinkedIn's terms don't allow scraping.
4. **Agreement with RevOps** on which unowned accounts ALF may work.

**The pilot stops at once** if a customer, partner or opted-out person is emailed, or anyone gets the same email twice.

---

*Built by Rasheed Samady. For the technical side, start with [`docs/design.md`](docs/design.md) and [`SETUP.md`](SETUP.md).*
