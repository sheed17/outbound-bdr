# Runbook

One page for the person on duty. On Railway, run commands as
`railway ssh -i ~/.ssh/railway_alf --service worker -- /app/.venv/bin/python -m bdr.cli <command>`.
Locally, use `uv run python -m bdr.cli <command>`.

## Stop everything now
- In Slack, type `/bdr pause`. Anyone can do it, and it takes effect at once. No email leaves after that.
- Gmail can't recall an email it has accepted. On resume, any accepted email not yet confirmed in Sent
  gets a "can't tell whether it went out" card (below).
- `/bdr resume` starts sending again (admins only). It re-checks every email before it goes:
  - an approval older than one business day goes back to a person;
  - waiting emails are spread across the sending window.
- If Slack itself is down, the worker service can be stopped in Railway (a deployment change: ask Rasheed
  first). Nothing sends without the worker.

## Autonomy (`AUTONOMY` on the worker)
- Each action is `approve` (a card, a person clicks) or `auto` (ALF does it and posts one line in Slack):
  `first_email`, `follow_up`, `reply`, `booking`. Example: `AUTONOMY=first_email=auto,follow_up=auto`.
- On `auto`, every check still runs: `ALLOWED_RECIPIENTS`, the daily cap, opt-outs, and `/bdr pause`.
- A reply goes by itself only when ALF is sure: a question, soft no, referral or check-back, read with at
  least 90% confidence, with no price, cost, contract or terms in it. Everything else, including every
  meeting request until calendar booking is built, comes to a person as a reply card with a suggested answer.
- In `DEMO_MODE`, follow-ups are 60 seconds apart, so `follow_up=auto` sends the whole sequence in minutes.
- Live mode refuses to start with any `auto` until John agrees in writing.
- Changing it is a Railway variable change: ask Rasheed first.

## Calendar booking
- The account executive's calendar is `account_executive` in the company file (`rasheed@trydeskpour.work` in the proof). If its sign-in lacks the calendar permission, the worker posts "Calendar booking is off" once and meetings are booked by hand.
- **Send and book** makes the Google Meet invite first, then sends the reply, then the HubSpot deal. If the calendar refuses, nothing is sent and an URGENT alert plus a `calendar_failed` card go to the reply owner: book it by hand in Google Calendar and HubSpot.
- "No longer free" in Slack: someone took the time since the draft. A new reply offering two free times is already drafted.
- Change time after a booking does not move the event yet: move it in Google Calendar and HubSpot by hand.
- `demo-reset` clears our records of an event but never deletes it from Google Calendar: delete test events there by hand.

## Slack log and team post
- ALF's channel gets one line per email sent, reply read and booking; open the thread for details.
- The team post (one per deal, Deskpour only) goes to `TEAM_SLACK_CHANNEL_ID`; empty means off. In live mode ALF never posts there.
- If a team post is missing after a Slack outage, check the `team_post:` row in `external_refs`; post it by hand rather than deleting the row.

## ALF in Claude (the MCP server)
- Connector URL: `https://outbound-bdr-production.up.railway.app/mcp`. People sign in with Slack as themselves.
- It is off unless PUBLIC_URL, SLACK_CLIENT_ID, SLACK_CLIENT_SECRET and SLACK_TEAM_ID are all set on the web service.
- Anyone signed in can pause. Only `ADMIN_SLACK_IDS` can resume. Nothing in it sends email or writes to HubSpot.
- To sign everyone out, delete the `access` and `refresh` rows in `mcp_grants` (ask first: that's deleting data).

## A card says "We can't tell whether the email went out" (`needs_human`)
ALF never resends when it is unsure (rule 5). This card appears when a send timed out or the worker
stopped mid-send, and the email was not found in the inbox's Sent folder.
1. Open that inbox's Sent folder in Gmail and search for the recipient.
2. Click **It was sent** if it is there, or **It was not sent** if it isn't.
   - "It was sent" carries on with the sequence.
   - "It was not sent" makes a new draft, which needs a new approval.
3. Until someone clicks, that contact gets nothing else.

## A "Job … failed and needs a person" alert
- A job is retried 5 times. An outage (Gmail, HubSpot, Slack or Claude down) is retried every 30 minutes
  for up to 3 days, then it fails.
- Read the error in the alert, and in the worker logs (`railway logs --service worker`).
- Fix the cause first: a key, a variable, or the outside service.
- There is no retry command yet. Putting a failed job back (setting it to `pending`) is a database change,
  so ask Rasheed first.

## Other alerts
- **An inbox is signed out:** run `gmail-login <inbox>` on a laptop, then update `GMAIL_REFRESH_TOKENS` on
  Railway (ask first). Its email waits in the meantime; the other inbox keeps sending.
- **An inbox reached its daily cap:** nothing to do. Its email goes out tomorrow.
- **The Gmail trial ends in N days:** decide whether to pay or stop before the date.
- **Replies weren't checked for an hour:** new cold email waits until polling works again. Check the
  worker logs.

## Before and after a live test run
1. `demo-preflight --email <test address>` must end with **Ready.** It checks:
   - Slack, HubSpot, Gmail and Claude answer;
   - each test address is in `ALLOWED_RECIPIENTS`, isn't suppressed and isn't already a contact;
   - at least 2 Gmail trial days are left.
2. `demo --email <test address>` starts the contact. The approval card arrives in Slack shortly.
3. Afterwards, `demo-reset` lists the test contacts and everything about them. It deletes nothing until
   you add `--yes`, and deleting on Railway needs Rasheed's yes.
   - Suppressions always stay: an unsubscribe is permanent.
   - HubSpot records stay too. Remove them by hand in the test portal if needed.
   - `--email <address>` clears just one test contact.
