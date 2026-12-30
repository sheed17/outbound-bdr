from datetime import UTC, datetime, timedelta

import pytest

from bdr.company import load_company
from bdr.config import Settings
from bdr.models import Company, Contact, Flag, Message, Suppression
from bdr.rules import OPT_OUT_LINE, copy_problems, new_text, send_blockers, with_footer

PROFILE = load_company("demo")
CLEAN = "Hey Dana,\n\nSaw Northlake is opening on Howard St.\n\nOpen to a quick chat?"


def settings(**kw):
    kw.setdefault("allowed_recipients", "dana@test.com, sam@test.com")
    return Settings(_env_file=None, **kw)


@pytest.fixture
def make(db):
    def _make(email="dana@test.com", status="approved", body=CLEAN, **msg):
        co = Company(name="Northlake", domain=email.split("@")[1], city="San Francisco")
        db.add(co)
        db.flush()
        c = Contact(company_id=co.id, first_name="Dana", email=email)
        db.add(c)
        db.flush()
        m = Message(
            contact_id=c.id,
            direction="out",
            step=1,
            status=status,
            subject="Northlake, Demo",
            body=with_footer(body, PROFILE),
            idempotency_key=f"{c.id}:1:1",
            **msg,
        )
        db.add(m)
        db.flush()
        return c, m

    return _make


def blockers(db, c, m, **kw):
    return send_blockers(db, c, m, settings(**kw), company=PROFILE)


def test_clean_approved_message_passes(db, make):
    assert blockers(db, *make()) == []


def test_company_profile_defaults_to_settings_company(db, make):
    assert send_blockers(db, *make(), settings()) == []


def test_proof_mode_blocks_unknown_recipient(db, make):
    assert blockers(db, *make(email="stranger@else.com")) == ["recipient_not_allowed"]


def test_suppressed_is_blocked_case_insensitively(db, make):
    c, m = make()
    c.email = "Dana@Test.com"
    db.add(Suppression(value="dana@test.com", scope="email"))
    db.flush()
    assert blockers(db, c, m) == ["suppressed"]


def test_kill_switch_blocks(db, make):
    db.add(Flag(name="sending_paused", value="true"))
    assert blockers(db, *make()) == ["sending_paused"]


def test_unapproved_message_is_blocked(db, make):
    assert blockers(db, *make(status="draft")) == ["not_approved"]


def test_all_reasons_are_returned_together(db, make):
    db.add(Flag(name="sending_paused", value="true"))
    c, m = make(email="stranger@else.com", status="draft", body=CLEAN + " It is $99 a month.")
    assert set(blockers(db, c, m)) == {"sending_paused", "recipient_not_allowed", "not_approved", "pricing"}


def test_edited_body_with_price_or_link_is_blocked(db, make):
    assert blockers(db, *make(body=CLEAN + "\n\nOnly $49 a month.")) == ["pricing"]
    assert blockers(db, *make(email="sam@test.com", body=CLEAN + "\n\nSee www.example.com")) == ["link"]


def test_missing_footer_is_blocked(db, make):
    c, m = make()
    m.body = CLEAN
    assert blockers(db, c, m) == ["footer_missing"]


def test_domain_opt_out_blocks_colleague(db, make):
    db.add(Suppression(value="test.com", scope="domain"))
    assert blockers(db, *make(email="sam@test.com")) == ["suppressed"]


def test_cc_recipients_are_checked(db, make):
    assert blockers(db, *make(cc=["boss@else.com"])) == ["recipient_not_allowed"]
    db.add(Suppression(value="sam@test.com", scope="email"))
    db.flush()
    c, m = make(email="dana2@test.com", cc=["Sam@test.com"])
    assert "suppressed" in blockers(db, c, m, allowed_recipients="dana2@test.com, sam@test.com")


def test_company_do_not_contact_blocks(db, make):
    c, m = make()
    db.get(Company, c.company_id).do_not_contact = True
    assert blockers(db, c, m) == ["do_not_contact"]


def test_unread_reply_blocks(db, make):
    c, m = make()
    db.add(Message(contact_id=c.id, direction="in", status="received", body="hi"))
    db.flush()
    assert blockers(db, c, m) == ["unprocessed_reply"]


def test_expired_and_superseded_are_blocked(db, make):
    now = datetime(2027, 1, 12, 18, tzinfo=UTC)
    c, m = make(expires_at=now - timedelta(minutes=1))
    assert send_blockers(db, c, m, settings(), company=PROFILE, now=now) == ["expired"]

    c2, m2 = make(email="sam@test.com")
    c2.step = 1  # step 1 already went out, so this email 1 is stale
    assert blockers(db, c2, m2) == ["superseded"]


def test_reply_draft_superseded_by_newer_inbound(db, make):
    c, m = make()
    first = Message(contact_id=c.id, direction="in", status="received", category="question", body="a")
    db.add(first)
    db.flush()
    m.step, m.answers_message_id = None, first.id
    assert blockers(db, c, m) == []
    db.add(Message(contact_id=c.id, direction="in", status="received", category="question", body="b"))
    db.flush()
    assert blockers(db, c, m) == ["superseded"]


def test_unsubscribe_word_in_signature_is_ignored():
    raw = (
        "Sounds good, let's talk.\n\n--\nDana Lee\nTo unsubscribe from our newsletter, reply STOP\n\n"
        "On Tue, Jan 12, 2027 at 9:00 AM Rasheed <r@x.test> wrote:\n> Open to a quick chat?\n> unsubscribe"
    )
    assert new_text(raw) == "Sounds good, let's talk."


def test_new_text_strips_html_and_outlook_quotes():
    raw = "<div>Yes please<br>Thursday?</div><div>-----Original Message-----<br>From: R</div>"
    assert new_text(raw) == "Yes please\nThursday?"


def test_signoff_is_added_once_with_no_opt_out_line_or_address():
    once = with_footer(CLEAN, PROFILE)
    assert with_footer(once, PROFILE) == once
    assert once == CLEAN + "\n\nRasheed Samady, BDR | Deskpour"
    assert OPT_OUT_LINE not in once and "CHANGE_ME" not in once


def test_a_company_footer_goes_under_the_signoff():
    with_legal = PROFILE.model_copy(update={"footer": 'Reply "stop" to opt out.\nPO Box 1, Oakland CA'})
    once = with_footer(CLEAN, with_legal)
    assert once.endswith('Rasheed Samady, BDR | Deskpour\n\nReply "stop" to opt out.\nPO Box 1, Oakland CA')
    assert with_footer(once, with_legal) == once
    assert copy_problems(once, company=with_legal) == []


@pytest.mark.parametrize(
    "signoff,line",
    [
        (
            {"name": "Rasheed Samady", "title": "BDR", "phone": "", "company": "Deskpour"},
            "Rasheed Samady, BDR | Deskpour",
        ),
        (
            {"name": "Rasheed Samady", "title": "BDR", "phone": "415-555-0100", "company": "Deskpour"},
            "Rasheed Samady, BDR | 415-555-0100 | Deskpour",
        ),
        ({"name": "Rasheed Samady", "company": "Deskpour"}, "Rasheed Samady | Deskpour"),
    ],
)
def test_signoff_line_skips_what_is_empty(signoff, line):
    from bdr.company import SignOff

    assert SignOff(**signoff).line() == line


def test_old_emails_with_the_opt_out_footer_still_strip_cleanly():
    from bdr.rules import body_without_footer

    old = CLEAN + "\n\nRasheed, Deskpour\n" + OPT_OUT_LINE + "\nCHANGE_ME"
    assert body_without_footer(old, PROFILE) == CLEAN


@pytest.mark.parametrize(
    "body,problem",
    [
        ("See https://x.com", "link"),
        ("It is $99 a month", "pricing"),
        ("Great coffee — fast", "em_dash"),
        ("Congrats \U0001f389", "emoji"),
        ("Hope this finds you well", "banned_phrase"),
        ("Happy to answer any questions", "banned_phrase"),
        ("word " * 86, "too_long"),
    ],
)
def test_copy_problems(body, problem):
    assert problem in copy_problems(body)


def test_clean_copy_passes():
    assert copy_problems(CLEAN) == []


def test_signoff_words_do_not_count_toward_length():
    assert copy_problems(with_footer("word " * 85, PROFILE), company=PROFILE) == []


def test_reply_skips_only_the_length_check():
    assert copy_problems("word " * 120, cold=False) == []
    assert copy_problems("word " * 120 + " $5", cold=False) == ["pricing"]


def test_email_without_our_signoff_is_blocked(db, make):
    c, m = make()
    m.body = m.body.replace(PROFILE.signoff.line(), "Rasheed")
    assert blockers(db, c, m) == ["footer_missing"]


def test_live_mode_refuses_to_send_with_an_empty_footer(db, make):
    c, m = make()
    live = Settings(_env_file=None, mode="live", company="realco")
    assert "footer_required" in send_blockers(db, c, m, live, company=PROFILE)
    with_legal = PROFILE.model_copy(update={"footer": "PO Box 1, Oakland CA"})
    m.body = with_footer(CLEAN, with_legal)
    assert "footer_required" not in send_blockers(db, c, m, live, company=with_legal)


def test_proof_mode_sends_with_an_empty_footer(db, make):
    assert PROFILE.footer == ""
    assert blockers(db, *make()) == []


@pytest.mark.parametrize(
    "before,after",
    [
        (  # John 2a: the greeting shares a line with the sentence
            "Hey Dana, wanted to make sure this didn't get flagged to spam.",
            "Hey Dana,\n\nWanted to make sure this didn't get flagged to spam.",
        ),
        (  # John 3a: greeting on the body line, question already apart
            "Hey Dana, wanted to share a bit more. Our brewer is fast.\n\nAny opposition to sharing more?",
            "Hey Dana,\n\nWanted to share a bit more. Our brewer is fast.\n\nAny opposition to sharing more?",
        ),
        (  # a closing question at the end of the last paragraph moves to its own line
            "Hi Dana,\n\nThanks for asking. A tasting takes about 30 minutes. Does Thursday work?",
            "Hi Dana,\n\nThanks for asking. A tasting takes about 30 minutes.\n\nDoes Thursday work?",
        ),
        (  # already laid out: unchanged
            CLEAN,
            CLEAN,
        ),
        (  # no closing question: unchanged after the greeting
            "Hi Dana, I certainly don't want to make myself a pest. I'd love to connect.",
            "Hi Dana,\n\nI certainly don't want to make myself a pest. I'd love to connect.",
        ),
    ],
)
def test_layout_moves_lines_and_keeps_words(before, after):
    from bdr.rules import layout

    assert layout(before) == after
    assert [w.lower() for w in before.split()] == [w.lower() for w in after.split()]  # same words


def test_new_text_handles_a_wrapped_gmail_quote_header():
    raw = 'Yes please.\n\nOn Tue, Feb 9, 2027 at 10:00 AM Rasheed\n<r@demo.test> wrote:\n> Reply "stop"'
    assert new_text(raw) == "Yes please."


def test_strip_ours_removes_our_footer_lines():
    from bdr.rules import strip_ours

    assert strip_ours(with_footer("Thanks, sounds good.", PROFILE), PROFILE) == "Thanks, sounds good."


@pytest.mark.parametrize(
    "body", ["I'll make this my last note.", "This is my final email.", "One last note from me."]
)
def test_last_note_wording_is_banned(body):
    assert "banned_phrase" in copy_problems(body)
