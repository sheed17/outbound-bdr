# Decisions

- 2026-12-27: Fresh repo. No code from earlier projects.
- 2026-12-27: The proof runs as a made-up company; moving to Brewbird is a profile and key change.
- 2026-12-29: Proof mode runs only as COMPANY=demo and live mode refuses demo, so no brand name is needed in code.
- 2026-12-29: The test database is migrated once and truncated per test, because the workflow commits across sessions.
- 2026-12-29: The contact state machine also returns an "alert a human" flag (`transition()`); `next_state()` is unchanged.
- 2026-12-29: The job queue measures the 3-day outage limit from a job's first failure (`Job.down_since`).
- 2026-12-29: The CRM interface gains `find_call_task(key)`, so a retry after a timeout never creates a second call task. Task 8 must search HubSpot by that key.
- 2026-12-29: An approved email that expires, or a stale approval found at resume, goes back for approval while the contact stays SENDING. The state table has no SENDING to AWAITING_APPROVAL edge.
- 2026-12-29: A permanent send blocker (suppressed, do not contact, recipient not allowed) on any recipient, CC included, cancels the email and stops the contact.
- 2026-12-29: `pause_all` asks the provider to pause queued mail and leaves those emails `queued`. The queued-for-a-business-day alert catches anything left over. Revisit in Task 9 once Smartlead's pause and resume are proven.
- 2026-12-29: Reply-draft nudges go to the owner at 30 minutes and the backup at 2 clock hours. Working-hours math comes later.
- 2026-12-29: Interested-reply call tasks are created when the reply is read; the daily `call_queue` fills the other slots.
- 2026-12-29: Cold outreach only to companies with at most 250 Bay Area employees (exactly 250 is fine). Over 250 is `too_large_for_outbound`: no research beyond the size check and no cold email. The cap never applies to people who come to us (replies, inbound forms, website visitors, referrals, leads a rep adds by hand); they go to a person at any size. A public vendor request from a larger company is flagged for a person, never emailed. `max_bay_area_employees` and a `too_obvious` name list live in the company profile. Size is checked before paid lookups. Headcount counts no longer stop at 60: total size of 250 or less checks only the minimum; otherwise use the profile-search total, or count to 251. Unknown size stays `verify_on_call`. Plan 3 updated; not built yet.
