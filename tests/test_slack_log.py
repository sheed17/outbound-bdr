"""ALF's Slack log (one line per event, details in the thread) and the team-channel deal post
(plan 1, After Task 10, items 6 and 7; relays 015 and 019)."""

import json

from test_booking import AT, answer, booking, meeting
from test_workflow import Harness

from bdr.adapters.chat import team_post_blocks

TEAM = "C-team"


def lines(h):
    return [line for line, _ in h.chat.logs]


def test_a_sent_email_is_one_line_naming_the_person_and_company(session_factory):
    h = Harness(session_factory)
    cid = h.started()
    h.approve(cid)
    h.run()
    assert lines(h) == ["✉️ Emailed Dana, Northlake"]
    assert h.chat.logs[0][1].startswith("email 1: ")  # the details go in the thread


def test_a_reply_is_one_line_and_its_reading_is_in_the_thread(session_factory):
    from test_workflow import read

    h = Harness(session_factory)
    cid = h.started()
    h.approve(cid)
    h.reply(cid, "Not for us, thanks.", read("firm_no"))
    assert "💬 Reply from Dana, Northlake" in lines(h)
    assert ("💬 Reply from Dana, Northlake", "Read as firm no.") in h.chat.logs


def test_a_booking_is_logged_once_even_when_the_job_runs_again(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    h.run()
    booked = [x for x in h.chat.logs if x[0].startswith("📅")]
    assert booked == [("📅 Booked Dana, Northlake", "For Thursday, February 11 at 10:00 AM PT, by <@U1>.")]
    assert not any("📅" in a for a in h.chat.alerts)  # a log line now, not an alert


def test_deskpour_posts_one_team_post_per_deal_in_the_short_layout(session_factory):
    h = booking(session_factory, team_slack_channel_id=TEAM)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    h.run()
    (deal,) = h.crm.deals
    ((text, blocks),) = h.chat.team
    assert text == "🔔 Meeting booked: Dana, Northlake"
    shown = json.dumps(blocks)
    assert "*BDR:* Rasheed Samady" in shown and "*AE:* Rasheed Samady" in shown
    assert "*Company:* Northlake" in shown
    (button,) = blocks[-1]["elements"]
    assert button["url"].startswith("https://app.hubspot.com/contacts/248585668/record/0-3/")
    assert "Thursday" not in shown and "Can we talk" not in shown  # no email text in the post
    assert deal


def test_the_bdr_is_on_the_deal_when_it_is_made_never_after(session_factory):
    """Brewbird's #bell post goes out seconds after the deal is made: an empty BDR shows to everyone."""
    h = booking(session_factory, team_slack_channel_id=TEAM)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    (deal,) = h.crm.deals
    assert deal["credit"].bdr == "Rasheed Samady"


def test_no_team_post_in_live_mode_or_without_a_channel(session_factory):
    h = booking(session_factory)
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    assert h.crm.deals and not h.chat.team

    h = booking(session_factory, team_slack_channel_id=TEAM)
    h.settings.mode = "live"  # Brewbird's HubSpot already posts to #bell
    cid = h.started("sam@test.com", company_id=h.company("Ridgeline", "test.org"))
    h.wf.on_call_outcome(cid, "booked", AT)
    h.run()
    assert h.crm.deals and not h.chat.team


def test_a_failed_team_post_is_retried_and_still_posts_once(session_factory):
    h = booking(session_factory, team_slack_channel_id=TEAM)
    calls = []
    real = h.chat.post_team

    def flaky(text, blocks):
        calls.append(text)
        if len(calls) == 1:
            raise RuntimeError("slack is down")
        real(text, blocks)

    h.chat.post_team = flaky
    cid = meeting(h)
    h.wf.approve(answer(h, cid).id, "U1")
    h.run()
    h.advance(minutes=30)
    assert len(calls) >= 2 and len(h.chat.team) == 1


def test_the_layout_has_one_button():
    blocks = team_post_blocks(
        "🔔 Meeting booked: Mike Tran, Ridgeline", "Ann", "Ben", "Ridgeline", "https://x"
    )
    assert [b["type"] for b in blocks] == ["section", "section", "actions"]
    assert len(blocks[-1]["elements"]) == 1
