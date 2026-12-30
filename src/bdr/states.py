"""The contact state machine. Pure: no database, no clock, no I/O."""

from dataclasses import dataclass
from enum import StrEnum


class State(StrEnum):
    READY = "ready"
    AWAITING_APPROVAL = "awaiting_approval"
    SENDING = "sending"
    WAITING = "waiting"
    CONVERSING = "conversing"
    PAUSED = "paused"
    HUMAN_HOLD = "human_hold"
    BOOKED = "booked"
    STOPPED = "stopped"
    SUPPRESSED = "suppressed"
    ENDED = "ended"


class Event(StrEnum):
    DRAFTED = "drafted"
    APPROVED = "approved"
    REJECTED = "rejected"
    DRAFT_EXPIRED = "draft_expired"
    SENT = "sent"
    SEND_UNKNOWN = "send_unknown"
    FOLLOW_UP_DUE = "follow_up_due"
    CALL_NO_ANSWER = "call_no_answer"
    CALL_CONNECTED = "call_connected"
    CALL_BOOKED = "call_booked"
    CALL_STOP = "call_stop"
    REPLY_ENGAGED = "reply_engaged"
    REPLY_OUT_OF_OFFICE = "reply_out_of_office"
    REPLY_CHECK_BACK = "reply_check_back"
    REPLY_STOP = "reply_stop"
    REPLY_UNCLEAR = "reply_unclear"
    REPLY_UNSUBSCRIBE = "reply_unsubscribe"
    RESUME_SEQUENCE = "resume_sequence"
    RESUME_CONVERSATION = "resume_conversation"
    CONVERSATION_QUIET = "conversation_quiet"
    CONVERSATION_OVER = "conversation_over"
    HUMAN_CONTINUE = "human_continue"
    HUMAN_ENGAGE = "human_engage"
    MEETING_BOOKED = "meeting_booked"
    MEETING_LOST = "meeting_lost"
    STOP = "stop"


SEQUENCE_STATES = frozenset({State.READY, State.AWAITING_APPROVAL, State.SENDING, State.WAITING})
TERMINAL_STATES = frozenset({State.BOOKED, State.STOPPED, State.SUPPRESSED, State.ENDED})
_STOPS = {Event.CALL_STOP, Event.REPLY_STOP, Event.STOP}
_HOLDS = {Event.CALL_CONNECTED, Event.REPLY_UNCLEAR}


class InvalidTransition(Exception):
    pass


@dataclass(frozen=True)
class Transition:
    state: State
    alert: bool = False  # a human must look: the event arrived somewhere it cannot act


def transition(state: State, event: Event, step: int, max_step: int = 4) -> Transition:
    """Rows are checked top to bottom; the first match wins. `step` is sequence emails sent."""
    done = step >= max_step
    if event is Event.REPLY_UNSUBSCRIBE or state is State.SUPPRESSED:
        return Transition(State.SUPPRESSED)
    if event in (Event.CALL_BOOKED, Event.MEETING_BOOKED):
        return Transition(State.BOOKED)
    if event in _STOPS:
        return Transition(State.BOOKED, alert=True) if state is State.BOOKED else Transition(State.STOPPED)
    if event in _HOLDS:
        if state in SEQUENCE_STATES or state in (State.PAUSED, State.ENDED):
            return Transition(State.HUMAN_HOLD)
        return Transition(state, alert=True)
    if event is Event.CALL_NO_ANSWER:
        return Transition(state)
    if event in (Event.REPLY_ENGAGED, Event.REPLY_CHECK_BACK):
        if state in (State.BOOKED, State.STOPPED):
            return Transition(state, alert=True)
        return Transition(State.CONVERSING if event is Event.REPLY_ENGAGED else State.PAUSED)
    if event is Event.REPLY_OUT_OF_OFFICE:
        return Transition(State.PAUSED if state in SEQUENCE_STATES else state)
    if event is Event.SENT:
        return Transition(State.WAITING if state is State.SENDING else state)

    if state is State.HUMAN_HOLD and event is Event.HUMAN_CONTINUE:
        return Transition(State.READY if step == 0 else State.WAITING)
    to = _OWN_EVENTS.get((state, event))
    if to is None:
        raise InvalidTransition(f"{event.name} in {state.name}")
    return Transition(to(done) if callable(to) else to)


_OWN_EVENTS: dict = {
    (State.SENDING, Event.SEND_UNKNOWN): State.HUMAN_HOLD,
    (State.READY, Event.DRAFTED): State.AWAITING_APPROVAL,
    (State.AWAITING_APPROVAL, Event.APPROVED): State.SENDING,
    (State.AWAITING_APPROVAL, Event.REJECTED): State.STOPPED,
    (State.AWAITING_APPROVAL, Event.DRAFT_EXPIRED): State.READY,
    (State.WAITING, Event.FOLLOW_UP_DUE): lambda done: State.ENDED if done else State.READY,
    (State.PAUSED, Event.RESUME_SEQUENCE): lambda done: State.ENDED if done else State.READY,
    (State.PAUSED, Event.RESUME_CONVERSATION): State.CONVERSING,
    (State.CONVERSING, Event.CONVERSATION_QUIET): State.CONVERSING,
    (State.CONVERSING, Event.CONVERSATION_OVER): State.ENDED,
    (State.HUMAN_HOLD, Event.HUMAN_ENGAGE): State.CONVERSING,
    (State.BOOKED, Event.MEETING_LOST): State.CONVERSING,
}


def next_state(state: State, event: Event, step: int, max_step: int = 4) -> State:
    return transition(state, event, step, max_step).state
