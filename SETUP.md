# Setup

## Today: enough to build Tasks 1 to 5
1. Install Git, Docker Desktop, [uv](https://docs.astral.sh/uv/) and Claude Code.
2. Create a **private** GitHub repo on your own account.
3. Open this folder in the terminal and run:

```bash
git init && git add . && git commit -m "chore: design, plans and rules"
git remote add origin <your repo URL>
git branch -M main && git push -u origin main
cp .env.example .env
claude plugin install superpowers@claude-plugins-official
claude plugin install context7@claude-plugins-official
claude
```

4. Paste the prompt below.

## Get each account only when its task starts

| Before | Get | Cost |
| --- | --- | --- |
| Task 1 deploy | Railway account, Hobby plan | $5 a month plus usage |
| Task 6 | Anthropic API key, with a spending limit | Pay as you go |
| Task 7 | Your own free Slack workspace and a Slack app | Free |
| Task 8 | A free HubSpot account, a developer test account inside it, and a service key in the test account (see below) | Free |
| Task 9 | Google Workspace trial with two inboxes on two domains (see below) | 14-day trial, then about $7 to $8.40 per inbox a month; domains about $13 a year each |
| Plan 2 | Tavily key (`TAVILY_API_KEY`, from app.tavily.com; a daily run uses at most 30 basic searches, 1 credit each, so about 650 a month), Socrata app token | Free |
| Plan 3 | One Apify account and token (`APIFY_TOKEN`), paid plan with a monthly limit. It covers all LinkedIn data and the email verifier. ALF runs every actor with limited permissions; never approve an actor's request for full account access | Capped at $1 a run, $3 a day and $60 a month in the app (`APIFY_MAX_USD_PER_RUN`, `_PER_DAY`, `_PER_MONTH`) |
| Plan 4 | Google Calendar access, Sentry, warmed domains. For the real thing: HubSpot access from Manit and John's written approval | Sentry has a free tier |

Plan 5 needs no new accounts. Tasks 1 to 5 of it can be built before plan 4, while you wait for approvals.

- Buy the domain a few days early if you can. New domains often land in spam at first, which is fine for the proof.
- Warm-up takes 2 to 3 weeks, so buy the real sending domains as soon as John approves.
- Do not start the Google Workspace trial until Task 9. It lasts 14 days.
- Pick a company name no real business uses, then fill in `companies/demo.yaml`.
- Make 5 or 6 free inboxes to play prospects and put them in `ALLOWED_RECIPIENTS`. Friends can play too if they agree. Unsubscribing is permanent, so keep one inbox only for that step.
- Put keys only in `.env` and Railway's variables. If ANTHROPIC_API_KEY is set in your terminal itself, Claude Code may bill that key instead of your subscription.

## HubSpot for the proof (Task 8)

HubSpot merged developer accounts into standard accounts (March 2026) and stopped new private apps (October 2026). Use a service key instead.

1. Sign up for a free HubSpot account. Never use Brewbird's.
2. **Development > Testing > Test Accounts > Create developer test account**. Name it `Deskpour Proof`. It expires after 90 days without API calls; the worker keeps it alive.
3. Inside the test account: **Development > Keys > Service keys > Create service key**, named `outbound-bdr`, with these scopes: `crm.objects.contacts.read`, `crm.objects.contacts.write`, `crm.objects.companies.read`, `crm.objects.companies.write`, `crm.objects.deals.read`, `crm.objects.deals.write`, `crm.objects.owners.read`, `crm.schemas.contacts.read`, `crm.schemas.contacts.write`, `crm.schemas.deals.read`, `crm.schemas.deals.write`, `oauth`, and, if they are listed, `crm.objects.tasks.write`, `crm.objects.emails.write`, `crm.objects.meetings.write`, `crm.schemas.tasks.write` and `crm.schemas.meetings.write` (setup adds a `bdr_ref` field to tasks and meetings). `hubspot-setup` and `demo-preflight` name any of these that is missing, in plain words.
5. Run `uv run python -m bdr.cli hubspot-setup` and paste the block it prints under `hubspot:` in `companies/demo.yaml`. It is safe to run again.
4. Put the key on `HUBSPOT_TOKEN` and the test account's ID on `HUBSPOT_PORTAL_ID` in `.env`, and later on the Railway **worker** only.

In proof mode the app refuses any token that is not from a developer test account, and always refuses Brewbird's portal. Service keys have no webhooks; nothing here needs them, because HubSpot is polled.

## Gmail for the proof (Task 9)

Two inboxes, `rasheed@deskpour.work` and `rasheed@trydeskpour.work`, in **one** Workspace, so one sign-in app covers both. Both domains are at Porkbun.

1. Start a Google Workspace Business Starter trial for `deskpour.work`, with yourself as admin (`rasheed@deskpour.work`, display name Rasheed Samady). Verify the domain when asked.
2. At Porkbun, for `deskpour.work`: delete any existing MX and parking records, then add MX `smtp.google.com` priority 1, TXT `@` `v=spf1 include:_spf.google.com ~all`, and TXT `_dmarc` `v=DMARC1; p=none`.
3. In the Admin console: **Account > Domains > Manage domains > Add a domain**, enter `trydeskpour.work`, choose **Secondary domain**, verify it at Porkbun, then **Activate Gmail** and add the same three records for it.
4. **Directory > Users > Add new user**: `rasheed@trydeskpour.work`, display name Rasheed Samady. It counts as a second paid user after the trial.
5. A day or so later: **Apps > Google Workspace > Gmail > Authenticate email**. For each domain, generate a 2048-bit key, add the TXT record at Porkbun (host `google._domainkey`), wait until it shows, then click **Start authentication**. Until then mail may land in spam, which is fine for the proof.
6. Go to [console.cloud.google.com](https://console.cloud.google.com) signed in as `rasheed@deskpour.work`. Create a project `outbound-bdr`, enable the **Gmail API**, and set the OAuth consent screen (Google Auth Platform > Branding / Audience) to **Internal**. Internal apps need no Google review, and their tokens don't expire after 7 days.
7. **Clients > Create client > Desktop app**, named `outbound-bdr`. Put its client ID and secret on `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET` in `.env`.
8. On your laptop, run `uv run python -m bdr.cli gmail-login rasheed@deskpour.work`. A browser opens; sign in as that inbox and allow **send** and **read**. The command adds the token to `GMAIL_REFRESH_TOKENS` in `.env` and never prints it. Repeat for `rasheed@trydeskpour.work`. That one is the account executive (`account_executive` in `companies/demo.yaml`), so the same command also asks for its **calendar**; allow all three. Signing it in again later replaces its token: copy the new `GMAIL_REFRESH_TOKENS` to Railway (step 10).
9. Run `uv run python -m bdr.cli gmail-check`. It confirms both inboxes answer and are on Deskpour's `sender_domains`.
10. Copy `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKENS` and `GMAIL_TRIAL_ENDS` (the trial's last day, `YYYY-MM-DD`) to the Railway **worker** only.
    Don't copy `GMAIL_REFRESH_TOKENS` out of `.env` by hand: the quotes and backslashes break it. This reads `.env`, checks the value is valid JSON and puts it on the clipboard without printing it:
    `uv run python -c "import json,sys; from bdr.config import Settings; v=Settings().gmail_refresh_tokens.get_secret_value(); json.loads(v); sys.stdout.write(v)" | pbcopy`

To add an inbox later: create the user, add a line under `sending_inboxes` in `companies/demo.yaml`, run step 8 for it, and update `GMAIL_REFRESH_TOKENS` on Railway. No code changes.

If you change either inbox's password, its token stops working: run step 8 again for that inbox. The trial allows 500 emails a day per inbox, far above what the proof sends. Add billing before day 14, or the Workspace is suspended.

## ALF in Claude (MCP server, optional)

1. In the Slack app's settings (api.slack.com/apps, the same app): **OAuth & Permissions → Redirect URLs**, add `https://outbound-bdr-production.up.railway.app/slack/oauth/callback`.
2. From **Basic Information**, copy the Client ID and Client Secret into Railway's web service as `SLACK_CLIENT_ID` and `SLACK_CLIENT_SECRET` yourself (never paste them in chat). Set `SLACK_TEAM_ID` to the workspace id (starts with T) and `PUBLIC_URL` to the Railway web URL.
3. In Claude: **Settings → Connectors → Add custom connector**, URL `https://outbound-bdr-production.up.railway.app/mcp`, and sign in with Slack.

## First prompt

> Read CLAUDE.md and docs/superpowers/plans/2026-12-27-01-walking-skeleton.md. Use superpowers:executing-plans. Create a branch, then do Tasks 1 through 5 in order, committing after each. I don't have outside accounts yet, so use the fakes and skip the Railway deploy step until I say it's ready. Stop after Task 5 and show me the test results and a plain-English summary of what works.

## Every session after that

> Read CLAUDE.md, check git log and the plan's checkboxes, and tell me where we are in three lines. Then do the next task.

Use `/clear` between tasks. If something breaks: "Use superpowers:systematic-debugging on this," then paste the error.
