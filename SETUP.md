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
| Task 8 | HubSpot developer account, then a test account | Free |
| Task 9 | Smartlead trial, one domain, two inboxes | Trial, then $94 a month; domain about $13 a year; inboxes $4.50 each |
| Plan 2 | Tavily key, Socrata app token | Free |
| Plan 3 | One Apify account and token, paid plan with a monthly limit. It covers all LinkedIn data and the email verifier | Capped at $60 a month in the app |
| Plan 4 | Google Calendar access, Sentry, warmed domains. For the real thing: HubSpot access from Manit and John's written approval | Sentry has a free tier |

Plan 5 needs no new accounts. Tasks 1 to 5 of it can be built before plan 4, while you wait for approvals.

- Buy the domain a few days early if you can. New domains often land in spam at first, which is fine for the proof.
- Warm-up takes 2 to 3 weeks, so buy the real sending domains as soon as John approves.
- Do not start the Smartlead trial until Task 9. It lasts 14 days.
- Pick a company name no real business uses, then fill in `companies/demo.yaml`.
- Make 5 or 6 free inboxes to play prospects and put them in `ALLOWED_RECIPIENTS`. Friends can play too if they agree. Unsubscribing is permanent, so keep one inbox only for that step.
- Put keys only in `.env` and Railway's variables. If ANTHROPIC_API_KEY is set in your terminal itself, Claude Code may bill that key instead of your subscription.

## First prompt

> Read CLAUDE.md and docs/superpowers/plans/2026-12-27-01-walking-skeleton.md. Use superpowers:executing-plans. Create a branch, then do Tasks 1 through 5 in order, committing after each. I don't have outside accounts yet, so use the fakes and skip the Railway deploy step until I say it's ready. Stop after Task 5 and show me the test results and a plain-English summary of what works.

## Every session after that

> Read CLAUDE.md, check git log and the plan's checkboxes, and tell me where we are in three lines. Then do the next task.

Use `/clear` between tasks. If something breaks: "Use superpowers:systematic-debugging on this," then paste the error.
