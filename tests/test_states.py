import random

import pytest

from bdr.states import SEQUENCE_STATES, Event, InvalidTransition, State, next_state, transition

S, E = State, Event


@pytest.mark.parametrize("state", list(State))
def test_unsubscribe_wins_from_every_state(state):
    assert next_state(state, Event.REPLY_UNSUBSCRIBE, 1) is State.SUPPRESSED


@pytest.mark.parametrize("event", list(Event))
def test_suppressed_never_changes(event):
    assert next_state(State.SUPPRESSED, event, 1) is State.SUPPRESSED


OUTSIDE = [e for e in Event if e.name.startswith(("CALL_NO", "CALL_CON", "CALL_BO", "CALL_ST", "REPLY_"))] + [
    Event.SENT,
    Event.STOP,
    Event.MEETING_BOOKED,
]


@pytest.mark.parametrize("event", OUTSIDE)
@pytest.mark.parametrize("state", list(State))
def test_outside_events_never_crash(state, event):
    for step in range(5):
        next_state(state, event, step)


def test_late_booked_call_wins():
    assert next_state(State.AWAITING_APPROVAL, Event.CALL_BOOKED, 1) is State.BOOKED


def test_follow_up_continues_then_ends():
    assert next_state(State.WAITING, Event.FOLLOW_UP_DUE, 3) is State.READY
    assert next_state(State.WAITING, Event.FOLLOW_UP_DUE, 4) is State.ENDED


def test_unanswered_call_changes_nothing():
    assert next_state(State.WAITING, Event.CALL_NO_ANSWER, 1) is State.WAITING


def test_resume_never_creates_a_fifth_email():
    assert next_state(State.PAUSED, Event.RESUME_SEQUENCE, 4) is State.ENDED


def test_late_reply_reopens_an_ended_contact():
    assert next_state(State.ENDED, Event.REPLY_ENGAGED, 4) is State.CONVERSING


def test_cannot_approve_without_a_draft():
    with pytest.raises(InvalidTransition):
        next_state(State.READY, Event.APPROVED, 1)


def test_side_contact_ends_after_its_own_max():
    assert next_state(State.WAITING, Event.FOLLOW_UP_DUE, 2, max_step=2) is State.ENDED


NOT_SUPPRESSED = [s for s in State if s is not S.SUPPRESSED]
NOT_BOOKED = [s for s in NOT_SUPPRESSED if s is not S.BOOKED]
HOLDABLE = [*SEQUENCE_STATES, S.PAUSED, S.ENDED]
OTHER_THAN_HOLDABLE = [s for s in NOT_SUPPRESSED if s not in HOLDABLE]
OOO_OTHER = [s for s in NOT_SUPPRESSED if s not in SEQUENCE_STATES]
ENGAGE_FROM = [s for s in NOT_SUPPRESSED if s not in (S.BOOKED, S.STOPPED)]

# (from, event, step, to, alert) — one entry per row of the plan's table, expanded over its states.
ROWS = (
    [(s, e, 1, S.BOOKED, False) for s in NOT_SUPPRESSED for e in (E.CALL_BOOKED, E.MEETING_BOOKED)]
    + [(S.BOOKED, e, 1, S.BOOKED, True) for e in (E.CALL_STOP, E.REPLY_STOP, E.STOP)]
    + [(s, e, 1, S.STOPPED, False) for s in NOT_BOOKED for e in (E.CALL_STOP, E.REPLY_STOP, E.STOP)]
    + [(s, e, 1, S.HUMAN_HOLD, False) for s in HOLDABLE for e in (E.CALL_CONNECTED, E.REPLY_UNCLEAR)]
    + [(s, e, 1, s, True) for s in OTHER_THAN_HOLDABLE for e in (E.CALL_CONNECTED, E.REPLY_UNCLEAR)]
    + [(s, E.CALL_NO_ANSWER, 1, s, False) for s in NOT_SUPPRESSED]
    + [(s, e, 1, s, True) for s in (S.BOOKED, S.STOPPED) for e in (E.REPLY_ENGAGED, E.REPLY_CHECK_BACK)]
    + [(s, E.REPLY_ENGAGED, 1, S.CONVERSING, False) for s in ENGAGE_FROM]
    + [(s, E.REPLY_CHECK_BACK, 1, S.PAUSED, False) for s in ENGAGE_FROM]
    + [(s, E.REPLY_OUT_OF_OFFICE, 1, S.PAUSED, False) for s in SEQUENCE_STATES]
    + [(s, E.REPLY_OUT_OF_OFFICE, 1, s, False) for s in OOO_OTHER]
    + [(S.SENDING, E.SENT, 0, S.WAITING, False)]
    + [(s, E.SENT, 1, s, False) for s in NOT_SUPPRESSED if s is not S.SENDING]
    + [(S.SENDING, E.SEND_UNKNOWN, 1, S.HUMAN_HOLD, False)]
    + [(S.READY, E.DRAFTED, 0, S.AWAITING_APPROVAL, False)]
    + [
        (S.AWAITING_APPROVAL, E.APPROVED, 0, S.SENDING, False),
        (S.AWAITING_APPROVAL, E.REJECTED, 0, S.STOPPED, False),
        (S.AWAITING_APPROVAL, E.DRAFT_EXPIRED, 0, S.READY, False),
        (S.WAITING, E.FOLLOW_UP_DUE, 1, S.READY, False),
        (S.WAITING, E.FOLLOW_UP_DUE, 4, S.ENDED, False),
        (S.PAUSED, E.RESUME_SEQUENCE, 2, S.READY, False),
        (S.PAUSED, E.RESUME_SEQUENCE, 4, S.ENDED, False),
        (S.PAUSED, E.RESUME_CONVERSATION, 2, S.CONVERSING, False),
        (S.CONVERSING, E.CONVERSATION_QUIET, 2, S.CONVERSING, False),
        (S.CONVERSING, E.CONVERSATION_OVER, 2, S.ENDED, False),
        (S.HUMAN_HOLD, E.HUMAN_CONTINUE, 2, S.WAITING, False),
        (S.HUMAN_HOLD, E.HUMAN_CONTINUE, 0, S.READY, False),
        (S.HUMAN_HOLD, E.HUMAN_ENGAGE, 2, S.CONVERSING, False),
        (S.BOOKED, E.MEETING_LOST, 2, S.CONVERSING, False),
    ]
)


@pytest.mark.parametrize("state,event,step,to,alert", ROWS, ids=lambda v: getattr(v, "name", str(v)))
def test_table_row(state, event, step, to, alert):
    t = transition(state, event, step)
    assert (t.state, t.alert) == (to, alert)


@pytest.mark.parametrize(
    "state,event",
    [
        (S.READY, E.FOLLOW_UP_DUE),
        (S.WAITING, E.APPROVED),
        (S.CONVERSING, E.DRAFTED),
        (S.ENDED, E.HUMAN_CONTINUE),
        (S.SENDING, E.DRAFT_EXPIRED),
        (S.STOPPED, E.RESUME_SEQUENCE),
    ],
)
def test_events_our_code_never_fires_there_raise(state, event):
    with pytest.raises(InvalidTransition):
        next_state(state, event, 1)


def test_random_walk_never_exceeds_four_sends_or_leaves_suppressed():
    rng = random.Random(1234)
    events = list(Event)
    for _ in range(10_000):
        state, step = State.READY, 0
        for _ in range(60):
            event = rng.choice(events)
            try:
                new = next_state(state, event, step)
            except InvalidTransition:
                continue
            if state is State.SUPPRESSED:
                assert new is State.SUPPRESSED
            if state is State.SENDING and event is Event.SENT:
                step += 1
            state = new
        assert step <= 4
