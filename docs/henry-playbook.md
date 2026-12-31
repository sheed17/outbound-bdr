# What Henry does, and what we copy

Distilled from an analysis of Henry Lai's HubSpot emails, given by Rasheed on 2026-12-27. Prospect names are left out on purpose. The six long case studies are all successes, so they show what can work, not how often it works.

John Ellis's Phases 1 to 4 are the default sequence. Everything here is how the system reacts, or an alternate to test.

## Copy

| Henry's habit | Evidence | In this system |
| --- | --- | --- |
| Contacts several people per company | 4.7 on average, often 3 to 5 roles on one day with a different angle each | Wide first: one person per company, a second if email 2 is ignored, 2 to 3 at top companies (P3 T4, T5) |
| Spreads across roles | Operations 22%, assistants 14%, office managers 13%, HR 13%. Rasheed is at 37% HR | At most one HR contact per company (P3 T4) |
| Doesn't fight a soft no | "Happy with our setup, I'll pass" got a free pop-up offer that day; a colleague booked 11 days later | Soft no gets a no-pitch pop-up draft (P1 T5) |
| Locks "next month" now | Sent a placeholder invite the same day; accepted at once | Placeholder invite on the reply card (P1 T5, P4 T3) |
| Comes back when he said he would | 3 to 5 months later, then through a colleague if there is no answer | Comebacks (P5 T3) |
| Gets routed inside the company | Referrals and CCs from colleagues are one of his four ways of booking | Referral drafts (P1 T5) |
| Calls after a long warm-up | A cold call 4 months after unanswered emails booked | Call card shows the full history (P5 T2) |
| Offers a 30-minute tasting | His "simplest ask" | Phase 3 alternate |
| Leaves the door open | Friendly last email | Phase 4 alternate |

## Style

- Henry, cold: greeting on its own line, 4 to 5 short paragraphs, one easy question, 50 to 80 words.
- Henry, replies: warm and personal. The person replying can add this; the system does not add emojis.
- John: greeting and first sentence on one line, one tight paragraph, then a short ask on its own line, 30 to 50 words. Best for nearby tastings and direct asks.

## Use only with approval

- **Naming customers.** Henry matches them by industry. Names go in `approved_customer_names` once John agrees.
- **30-day pilot.** Henry has offered one. The facts file says BDRs may not. Ask John.
- **Booking link.** Henry's signature link has produced meetings. We keep links out of cold email from new domains and offer the link after someone replies.
- **Past employers.** "Saw you were at a company that uses us." In the documented case the email got no reply and a later call booked it. Use it in call briefs first.
- **Exact lease details.** Only when the press or the company has published them.

## Not copied

- Following up on repeat email opens. Opens are unreliable, and earlier CRM data showed those tasks were rarely worked.

## Replies: how they really answer (read from about 400 sent replies in HubSpot and Gmail, Dec 30, 2026)

People and companies are left out. Used by `companies/<slug>/replies.yaml` and the reply prompt.

| | Henry | John | In ALF |
| --- | --- | --- | --- |
| Length | 2 to 4 short lines | 1 or 2 lines | Match theirs, under 70 words |
| Opens with | A reaction to one specific thing they said | The answer or the ask itself | Answer first, then one real reaction |
| Next step | Sends the calendar invite without being asked: "I went ahead and sent an invite for the 19th, accept if it works" | One exact proposal: "9:00 am Tuesday work?" | Two exact free times and "I'll send the invite"; books at once when they name a free time |
| Soft no | "No worries. The door is always open." No pitch | Rarely answers | One warm line and the free pop-up |
| Qualifies with | Where the office stands, growth, moves | "How many people are in the office, and what's the in-office policy?" | One question: how many on a busy day |
| Brings in | The account executive or John, the day before: "feel free to invite anyone else" | The person who can do it sooner | Plan 4 |
| Follow-up after silence | "Would now be a good time to connect?" | "Would Monday work for a quick call?" | Fresh exact times |

Not copied: emojis and smileys, customer names, links, and John's price quotes (pricing stays with account executives).
**Later:** an invite sent first as a hold, with the deal made only once they accept.
