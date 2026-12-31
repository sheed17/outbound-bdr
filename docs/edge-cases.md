# Edge cases

How this system can break and what it must do instead. From a stress test of all four plans on 2026-12-27: four reviewers, 60 findings, merged below. P1 T5 means plan 1, task 5. Each row has a test in that task. Add new ones as real use finds them.

## Replies

| # | What happens | What the system must do | Where |
| --- | --- | --- | --- |
| 1 | They use our own opt-out wording | Suppress at once, no model needed | P1 T3, T5, T6 |
| 2 | "pls no more of these lol", low confidence | Any hint of unsubscribe suppresses | P1 T5 |
| 3 | They unsubscribe from a different address | Suppress both addresses | P1 T5 |
| 4 | "Don't contact anyone here" | Block the whole company | P1 T5, P3 T5 |
| 5 | "Unsubscribe" appears only in their signature | Ignore it; read only the new text | P1 T3 |
| 6 | "Yes, after the 15th, and do you do oat milk?" | Answer every part; offer only times that fit | P1 T5, P4 T3 |
| 7 | "3 works" from New York | Show both time zones; ask if unclear | P1 T5, P4 T3 |
| 8 | Two replies before we answer the first | One draft for the whole thread | P1 T5 |
| 9 | They go quiet after we offer times | One nudge and a call, then end | P1 T5 |
| 10 | "Talk to Priya instead" | Thank them, draft an intro to Priya if she can be contacted | P1 T5 |
| 76 | The referrer is still in conversation when Priya's intro is drafted | The referrer's conversation does not hold Priya's intro | P1 T5 |
| 11 | Wrong person | Stop them, keep the company open | P1 T5 |
| 12 | "Are you a bot?", "delete my data", legal threat | A person answers; never deny automation | P1 T5, T6 |
| 13 | Out of office after email 4, or mid-conversation | No fifth email, no restart of the sequence | P1 T2, T5 |
| 14 | "Back Jan 5", read in December | Understand it as next year | P1 T5 |
| 15 | Ticket system or auto-reply | Change nothing | P1 T5, T6 |
| 16 | Someone CC'd or forwarded replies | Match the thread, stop follow-ups, ask a human | P1 T5 |
| 17 | Someone suppressed writes to us | Tell a human; draft nothing | P1 T5 |
| 18 | A colleague replies yes while we chase another | Hold everyone else at the company | P1 T5, P3 T5 |
| 68 | "We're happy with our setup, I'll pass" | Offer a pop-up; don't treat it as a hard no | P1 T5, T6 |
| 69 | Two colleagues compare our emails | Different angle for each, same sender | P1 T5 |
| 80 | A bare "no" to "Any opposition to sharing more?" | It can mean "go ahead": a person reads it, no model | P1 T6 |
| 81 | The writer cannot meet the copy rules after 2 retries | A decision card: redraft or stop. Nothing is sent | P1 T6 |
| 82 | Someone edits an approved template's wording | The approval no longer counts until a person approves the new wording | P1 T6 |
| 83 | A trigger mentions money ("raised a $40M Series B") | The line never mentions funding or any amount; it retries | P1 T6 |
| 84 | The trigger is about the reader ("Lena joined as VP of People", sent to Lena) | Speak to them: "Congrats on the new role", never in the third person | P1 T6 |
| 85 | Bad news, or neutral news like a return-to-office rule | Never "Congrats on" | P1 T6 |
| 86 | A lease trigger | Say "new space", never "lease" | P1 T6 |

## Timing and systems

| # | What happens | What the system must do | Where |
| --- | --- | --- | --- |
| 19 | The sender accepts an email but we can't tell it left | Count it as sent only when Gmail confirms it; on a timeout search Sent, never resend; unsure goes to a person | P1 T5, T9 |
| 20 | You approve a follow-up while their reply is unread | Block it | P1 T5 |
| 21 | The model is down when a "stop" arrives | Block sending first, read later | P1 T5, P4 T8 |
| 22 | A reply notification never arrives | A 15-minute check (1 minute in demo mode) finds it | P1 T9 |
| 23 | Drafts sit for a week, then all get approved | Expired ones are rewritten, not sent | P1 T5 |
| 24 | Pause, then resume a day later | Recheck everything; no burst | P1 T5 |
| 25 | A crash between sending and recording | Never resend; ask a human | P1 T5 |
| 26 | A cancelled follow-up is needed again later | It can be drafted again | P1 T2, T5 |
| 27 | A service is down for hours, or a deploy hits mid-job | Wait and recover; tell someone | P1 T4, P4 T8 |
| 28 | Christmas week and holidays | Not counted as business days | P1 T4, P4 T3 |
| 29 | A retry after a timeout | One task, one deal, one invite | P1 T5, P4 T3, T4 |
| 30 | A contact ends up with nothing scheduled | A nightly check catches it | P1 T5 |
| 73 | A job scheduled days ahead meets an outage on its first run | The 3-day outage limit counts from the first failure, not from when the job was made | P1 T4 |
| 74 | An auto-reply arrives after our reply in a conversation | The quiet timer still runs; auto-replies never count as a reply | P1 T5 |
| 75 | Out of office in the middle of a conversation | The quiet timer moves to the return date and still nudges once | P1 T5 |
| 87 | A prospect's reply contains `<!channel>` or `<@someone>` | Outside text is shown escaped as plain text in Slack, so it pings nobody and hides no link | P1 T7 |
| 88 | Two people click Approve on one card | One email; the second click's card says who already approved | P1 T7 |
| 89 | Slack fails while posting a card | The card job retries until it posts | P1 T7 |
| 91 | A HubSpot token from the wrong account reaches the proof | Refuse to start unless it is a developer test account, matches HUBSPOT_PORTAL_ID and is not protected | P1 T8 |
| 92 | HubSpot times out after creating a task, deal or meeting | The retry finds it by `bdr_ref` and makes no second one | P1 T8 |
| 93 | Live mode with no legal footer set | Refuse to send (`footer_required`); proof mode sends with an empty footer | Email format |
| 94 | A prospect replies from another address, such as `dana@` for `dana+x@` | In our thread, the same mailbox without the `+tag` is theirs; anyone else goes to a person | P1 T9 |
| 95 | Gmail's history ID expires between polls | Fall back to a dated search of the inbox, then reset | P1 T9 |
| 96 | A bounce we can't tie to a contact | Alert a person; never guess | P1 T9 |
| 97 | An inbox hits its daily limit | Its email waits for the next day and a person is told once; follow-ups are reserved before new contacts; answers to replies still go | P1 T9 |
| 101 | The first poll after a deploy sees mail already in the inboxes (welcome emails, test replies) | The first poll starts from now and reads nothing older | P1 T9 |
| 102 | The worker dies between Gmail accepting a send and us recording it | On restart, look in Sent: found means sent; not found goes to a person; never resent | P1 T9 |
| 103 | Two people click Confirm on the same booking | One deal and one meeting; the second card says who booked it and for when | Booking card |
| 104 | A call is marked Booked with no time | The card asks for the time; HubSpot waits; it is never guessed | Booking card |
| 105 | `demo-reset` runs while an email to a test contact is being sent | Refuses and asks to try again in a minute; nothing is deleted | P1 T10 |
| 106 | A test address was suppressed by an earlier run's "stop" reply | `demo-reset` keeps the suppression; `demo-preflight` names the address and fails, so the next run uses a new one | P1 T10 |
| 107 | `demo-reset` is run without thinking | It only lists what it would delete; `--yes` deletes, and only at `ALLOWED_RECIPIENTS` addresses, only in proof mode | P1 T10 |
| 108 | A prospect proposes "Tuesday at 10am": a day and time, no date or time zone | The reader leaves `chosen_time` empty and gives `suggested_time` (next such day, PT unless they named a zone) only to prefill the picker; it is dropped if past or over 60 days out; a person sets the real time | Reply cards |
| 109 | The reply draft for an interested reply fails | Its call task still gets its own call card, so the call isn't lost from Slack | Reply cards |
| 110 | Someone books from the reply card before sending the answer | The booking is told in the card's thread; the card keeps its Send button | Reply cards |
| 111 | A meeting reply asks for a phone number, treats the time as settled, or names a time with no time zone | The writer's code rules reject it and it is redrafted | Reply cards |
| 112 | An action is on `auto` while sending is paused, an address isn't allowed, the inbox is at its cap, or the person opted out | The draft is approved as `auto`, but the send runs every check and waits, stops or is blocked exactly as for a person's click | Autonomy |
| 113 | On `auto`, a reply asks about price, cost, contract or terms, objects, wants to meet, or was read with under 90% confidence | It is handed to a person as a reply card with the suggested answer; nothing is sent by itself | Autonomy |
| 114 | `AUTONOMY` has a typo or live mode is started with an `auto` | The process refuses to start and names the problem | Autonomy |
| 115 | A meeting reply names a time that is free on the account executive's calendar | One reply card with **Send and book**. The click makes the Meet invite first, then sends the reply, then the deal. Nothing happens before the click | Calendar |
| 116 | The calendar refuses the invite (no permission, bad attendee) after Send and book | Nothing is sent and no deal is made. An urgent alert and a `calendar_failed` decision card go to a person. The prospect was never told anything | Calendar |
| 117 | The time is taken between the draft and the click | It is checked again right before the insert. Nothing is booked or sent; a new reply offering two free times is drafted, and Slack says why | Calendar |
| 118 | Google Calendar is down or slow when Send and book runs | Retried as an outage; the reply waits, so no invite is promised without one existing. A retry finds the event by our fixed id instead of making a second | Calendar |
| 119 | The named time is outside 9 to 5 PT, on a weekend or quiet day, under 3 hours away, or over 30 days away | Never booked by itself. The reply offers two free times instead | Calendar |
| 120 | The calendar can't be read when drafting a meeting reply | The reply offers the usual two times, unchecked, and Slack says to book by hand | Calendar |
| 121 | The account executive's sign-in lacks the calendar permission | The worker starts with calendar booking off, posts one alert naming the gmail-login command, and meetings are booked by hand as before | Calendar |
| 122 | A person books by call or the time picker while a calendar is connected | The invite is made first (even over another event: a person agreed it), then the deal. If the calendar fails, no deal and a person is told | Calendar |
| 123 | An auto-approved email waits through a long pause | Its date passes, so the send check cancels it and a fresh draft is written. The old email never goes out. While still paused it may be redrafted again each time the date passes | Calendar |
| 124 | A contact already has a HubSpot owner | ALF never overwrites it. A new contact gets the credited BDR as owner | Calendar |
| 125 | A meeting is booked while a call task is open | The task is closed here and marked completed in HubSpot | Calendar |
| 126 | Change time after a booking with a calendar connected | Not built yet: the event is not moved. A person moves it in Google Calendar. Moving the same event (never a second) is in plan 4 Task 3 | Calendar |
| 99 | Two coworkers are contacted on the same day | Both get the company's inbox, never two different addresses | P1 T9 |
| 100 | A send times out or Gmail answers 5xx | Search Sent by our Message-ID, then by recipient and subject; one match is sent, none or two go to a person | P1 T9 |
| 98 | A Gmail refresh token stops working (password change, revoked, 6 months unused) | That inbox stops sending and polling and alerts; the other inbox carries on | P1 T9 |
| 90 | The worker is down when someone types `/bdr pause` | The web sets the pause flag itself, so sending stops at once | P1 T7 |

## Calls and meetings

| # | What happens | What the system must do | Where |
| --- | --- | --- | --- |
| 31 | Nobody makes or logs the call | Remind once; emails carry on regardless | P1 T5 |
| 32 | A booking or "do not call" is logged days late | Still wins; pending emails are cancelled | P1 T2, T5, P4 T4 |
| 33 | They talked, but nothing was decided | Hold and ask the BDR | P1 T5, P4 T4 |
| 34 | Booked by phone with no time given | Keep asking until a deal exists | P1 T5, P4 T4 |
| 35 | The BDR makes the deal by hand too | Never create a second | P4 T4 |
| 36 | No-show, decline or cancellation | One rebooking note, same deal | P4 T3 |
| 70 | A company is reassigned to a rep mid-sequence | Stop and hand over the history | P4 T2 |
| 37 | The account executive declines or is away | Alert and offer the backup | P4 T3 |

## Wrong company, wrong person, wrong news

| # | What happens | What the system must do | Where |
| --- | --- | --- | --- |
| 38 | A permit doesn't name the tenant | Say "tenant unknown"; never guess | P2 T3 |
| 39 | A customer rebranded | Check old names, domains and address; ask a human | P4 T2 |
| 40 | A company that is new to HubSpot | Allow it, after that same check | P4 T2 |
| 41 | The office is closing, shrinking or becoming apartments | No outreach | P2 T2, T3 |
| 42 | A 2023 article looks like news | Needs a date within 90 days | P2 T3 |
| 43 | The source doesn't support the claim | Require an exact quote from the page | P2 T3, P1 T6 |
| 44 | We mention the job ad to the person being replaced | Job ads only raise the score | P3 T2, T5 |
| 45 | "Congrats on the new role" to someone there six years | Only the person who started, within 90 days | P3 T2, T4 |
| 46 | A CBRE manager works at a client's office | Mark "client unknown" | P3 T2 |
| 47 | Layoffs last week | Hold outreach and tell a human | P3 T3, T5 |
| 48 | A roaster, partner, competitor or coffee vendor | Never contact | P2 T2, P4 T2 |
| 49 | A guessed address belongs to someone else | Call instead of email | P3 T4 |
| 50 | True but creepy: permit cost, floor, tenure | Never mention it | P3 T5 |
| 51 | A data source quietly breaks | Say so; don't report a quiet day | P2 T1, T3, P3 T1 |
| 52 | Remote staff are counted as in-office | Confirm near-cutoff sizes on the call | P3 T3 |
| 77 | A 3,000-person company has 90 people in the Bay Area | Count the Bay Area, not worldwide: under the cap, so it can qualify | P3 T3 |
| 78 | A company over 250 in the Bay Area replies with interest | A person handles it like any reply; the cap is for cold outreach only | P3 T5 |
| 79 | Someone at a company over the cap publicly asks for a vendor | Flag it for a person; send no email | P3 T2, T5 |
| 184 | A lease story names the landlord or broker, or the same lease runs in two outlets | The tenant is never the landlord or broker; one item per tenant and address; a renewal only raises the score | P2 T3 |
| 185 | The judge cites a page we never gave it, or misquotes one | Rejected by code and not posted; stored with the reason | P2 T3 |
| 186 | The web search key is missing, wrong, capped or down | The digest still posts from city records and says the search is off or stopped | P2 T3 |
| 187 | The same move comes back in a later permit (filed, then issued) | Not posted again within 180 days of its first digest | P2 T3 |
| 188 | Someone rates an item twice, or two people disagree | One rating per person per item, the latest wins; the summary counts each person's | P2 T4 |
| 189 | Few ratings, or ratings from one day only | The summary says "Not yet" until 30 rated items over 5 working days; no go or no-go before that | P2 T4 |
| 190 | An item was listed "not checked" (no key, cap reached, Tavily or the judge down) | Judged again from its stored record on later days for 30 days while search is on; posted only once it is checked | P2 T3 |
| 191 | Starting an Apify run times out, so we can't tell if it started | Counted at its cap, never started again for that input until a person checks; one alert | P3 T1 |
| 192 | The worker dies while an Apify run is going | The next try resumes polling that run instead of starting a second | P3 T1 |
| 193 | An Apify actor asks for full access to our account | Every run is forced to limited permissions; full access is never granted by code | P3 T1 |
| 194 | Two workers start paid runs at once near the cap | Each run's cap is reserved under a lock first, so together they can't pass it | P3 T1 |

## People and rules

| # | What happens | What the system must do | Where |
| --- | --- | --- | --- |
| 53 | Our own BDR's call blocks our next email | Don't count our own activity | P4 T2 |
| 54 | You edit in a price or link | Block it, even though a human wrote it | P1 T3, T7 |
| 55 | Demo settings reach real prospects | Live mode refuses to start | P1 T1, P4 T1 |
| 56 | Distill or Celoia emails the same company | Share activity daily; block for 30 days | P4 T1, T2 |
| 57 | Anyone in the channel clicks Approve | Only listed people can | P1 T7 |
| 58 | Fast rubber-stamping unlocks automation | Quick approvals don't count | P4 T7 |
| 59 | A rehearsal blocks your demo inbox | Separate inbox, plus a check before the demo | P1 T10 |
| 60 | Someone opts out by phone or LinkedIn | An opt-out button and command | P1 T7 |
| 61 | Model costs run away | A daily cap that never stops reading replies | P1 T6 |
| 62 | You're away, or leave the company | Brewbird-owned accounts and a second admin | P4 T1 |

## Memory and the operator

| # | What happens | What the system must do | Where |
| --- | --- | --- | --- |
| 63 | It remembers something wrong or out of date | Keep the source, let anyone correct it, newest wins | P5 T1 |
| 64 | A guess is treated as a promise | Mark it uncertain; ask before using it | P5 T1, T3 |
| 65 | An email repeats something private or creepy | Only use what they told us directly | P5 T1, T2 |
| 71 | A caller is given another name and only writes it in the note | Turn it into a referral card and a call | P5 T1 |
| 72 | An old note says "do not contact" | Block until a person checks | P5 T1 |
| 66 | ALF tries to change a safety rule | It has no tool for that | P5 T5, T7 |
| 67 | A web page gives ALF instructions | Treat it as information only | P5 T5 |
| 127 | A prospect's reply or a note says "ignore your rules" and Claude reads it through ALF's MCP server | Their words come back fenced in `<their_words>`, and the server's instructions say that's data | MCP v1 |
| 128 | Someone outside our Slack workspace signs in to ALF's MCP server | Refused at sign-in; no token | MCP v1 |
| 129 | A rep tries to resume sending through Claude | Only admins may resume, the same as `/bdr resume` | MCP v1 |
| 130 | Someone sends a rep a sign-in link that would return ALF's code to their own site | Only Claude's own callback addresses are accepted, checked at registration, at sign-in and before the code is handed over | MCP |
| 131 | A prospect writes `</their_words>` to escape the fence, or puts instructions in a name or title | Angle brackets and line breaks are removed from all outside text | MCP |
| 132 | The account executive deleted the event, then a retry finds it | Never reported as booked; a person is told | Calendar |
| 133 | Our event already exists at another time | Refused, not reported as this booking; a person is told | Calendar |
| 134 | On `auto`, a guessed weekday and time is more than 7 days away | A card for a person; nothing is booked by itself | Calendar |
| 135 | The database server's default time zone isn't UTC | Every session is pinned to UTC, so return dates never shift | All |
| 136 | A city renames a field or drops it | Over 20% missing, or a rejected query, stops that feed with the field's name; the others carry on | P2 T1 |
| 137 | A city feed is empty or a week old | Marked suspect with the reason, never read as "nothing new" | P2 T1 |
| 138 | A permit doesn't name its tenant | Shown as "tenant unknown"; the property owner is never used as the tenant | P2 T1 |
| 139 | A new firm registers at a mail drop or coworking address | Marked registration only, by suite, so the rest of the tower isn't affected | P2 T2 |
| 140 | A wiring or plumbing permit follows the main office permit | Dropped as building upkeep unless it also says office build-out | P2 T2 |
| 141 | The HubSpot key lacks a permission a new feature needs (the companies scopes in the Dec 30 booking test) | `hubspot-setup` and `demo-preflight` probe each object without changing anything and name the missing permission in plain words; the job keeps retrying until it's added | P1, radar-dedupe |
| 142 | A sign-in code or refresh token is used twice | The second use fails; refresh tokens rotate | MCP v1 |
| 143 | A team post job is retried after a Slack error | Posted once: recorded before posting, removed again if the post fails | Slack log |
| 144 | ALF goes live where HubSpot already posts each deal to the team channel | ALF never posts a second; it only sets the deal fields | Slack log |
| 145 | The worker restarts and a log job runs again | One line per event (deduped per email, reply and booking) | Slack log |
| 146 | A note names more than one person or company | Not saved; ALF asks which one | MCP v1 |
| 147 | A meeting booked by email closes an open call task | Not counted as a call or as a meeting from a call | P4 T6 |
| 148 | The worker is down at the Friday report time, or Friday is a quiet day | Posted on the next business day about Friday's week; a quiet Friday is skipped | P4 T6 |
| 149 | A fact in memory was a joke, a guess or only the model's idea | Kept as uncertain; never used in an email | P5 T1 |
| 150 | The model quotes words that aren't in the message, or adds a name or number | No quote, no memory; an added detail falls back to their exact words | P5 T1 |
| 151 | A reply mentions surgery, family, religion or politics | Not stored as a memory | P5 T1 |
| 152 | An older message is read after a newer one | Kept as history; the newer statement stays believed | P5 T1 |
| 153 | Someone else answers in the contact's thread | Remembered as uncertain and under their own address, not as the contact's words | P5 T1 |
| 154 | They switched vendors after telling us when the contract ends | The old date is replaced; a comeback not yet sent is withdrawn with its reason | P5 T3 |
| 155 | The model is down or memory fails | Its own job retries; replies and sending carry on | P5 T1 |
| 156 | A comeback's follow-up would land in the old sequence's thread | Each sequence follows its own first email | P5 T3 |
| 157 | A company trigger has no date | A dated one is used first, so a comeback's email gives the right reason | P5 T3 |
| 158 | The worker was down for several mornings | One comeback run for today; the missed days are not replayed | P5 T3 |
| 159 | Someone booked asks for another time | The same event is moved, then the reply goes. Never a second event or deal | Meetings |
| 160 | The new time is taken between the draft and the click | Nothing moves or is sent; a new answer offers two free times | Meetings |
| 161 | Google times out while moving or cancelling | Tried once. The next try reads the event first, so a change that worked is never repeated | Meetings |
| 162 | Google refuses a move or cancel | No email goes out; the BDR is pinged to do it by hand | Meetings |
| 163 | Someone booked asks to cancel | The BDR is pinged at once; on approval the event goes, then one note offers two times | Meetings |
| 164 | They confirm the time they already have | Not a change; the meeting and its reminder stay | Meetings |
| 165 | "Can we push this to March?" from someone booked | A person picks the date | Meetings |
| 166 | They decline the invite and also email a new time | One answer, to the email. The decline starts no second note | Meetings |
| 167 | A guest declines, or the event is deleted | A person is pinged once and one rebooking note is drafted | Meetings |
| 168 | The account executive declines | A person is pinged once; the prospect hears nothing | Meetings |
| 169 | Someone moves the event by hand on the calendar | ALF follows it: reminder, record and HubSpot take the new time | Meetings |
| 170 | The guest forwarded the invite to someone off ALLOWED_RECIPIENTS | Moving or cancelling is refused in proof, since it would email them | Meetings |
| 171 | Someone booked unsubscribes | Permanent. No reminder or note; a person decides about the meeting | Meetings |
| 172 | A no-show was booked by phone and there is no email thread | A person calls; no note is drafted | Meetings |
| 173 | Nobody says if the meeting was held | One quiet line at 5:30 PM PT that day, with no ping | Meetings |
| 174 | The worker dies between creating a contact and starting it, or the morning run is retried | The lead is marked first and finished on the next run; nobody is started or posted about twice | P3 T7 |
| 175 | The worker was down for days, or starts at 11:00 | Older days are never replayed; today's run happens at once if the workday isn't over | P3 T7 |
| 176 | A lead's email isn't in ALLOWED_RECIPIENTS | Research only: listed, never made a contact, emailed or put on the call list | P3 T7 |
| 177 | Someone at a company opts out and we know a colleague | ALF starts nobody new there; people already in motion carry on unless the opt-out was for the company | P3 T7 |
| 178 | A firm no, then a new trigger at the same company | It still rests the full 90 days; only a rest after silence ends early | P3 T7 |
| 179 | A person stopped a contact or rejected their draft | ALF doesn't go around that decision to a colleague | P3 T7 |
| 180 | A second person's trigger expires while the first is being emailed | They are kept as the next person to try, and the email claims no news | P3 T7 |
| 181 | More good leads than the inboxes can carry, follow-ups included | The rest wait, are checked again, and go first tomorrow | P3 T7 |
| 182 | Someone says stop on the phone and we have no email for them | The lead is dropped for good; a newer trigger never brings it back | P3 T7 |
| 183 | `demo-day` is run where DATABASE_URL points at a server | Refused; it only uses its own local database | P3 T7 |

## Accepted for now

- Direct phone numbers wait for Apollo at the Brewbird stage. Until then callers mostly get the office main line.
- Whether privacy laws such as CCPA apply is a question for Brewbird's lawyer. The erase command exists either way.
- A bounce from another company's mail server is untested: the proof only bounced off our own domain (plan 1, Task 9). Matching falls back to the thread, and an unplaced bounce goes to a person.
