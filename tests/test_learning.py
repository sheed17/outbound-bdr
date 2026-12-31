"""Learning from what people change: evidence and suggestions, never a change by itself."""

from datetime import timedelta

from test_workflow import START, Harness

from bdr.learning import Change, edits_and_rejections, suggest_lessons

SINCE = START - timedelta(days=1)


def change(i, before, after, template="t-1@v1"):
    return Change(
        i, i, i, "edited" if after else "rejected", "first email", template, "U1", START, before, after
    )


def test_edits_and_rejections_come_from_approvals(session_factory):
    h = Harness(session_factory)
    dana, sam, lee = h.started(), h.started("sam@test.com"), h.started("lee@test.com")
    h.approve(dana, edited_body="Hi Dana,\n\nCongrats on the new office.\n\nOpen to a chat?")
    h.wf.reject(h.draft(sam).id, "U2")
    h.approve(lee)  # unchanged: nothing to learn
    with h.sf() as s:
        edit, rejection = edits_and_rejections(s, SINCE)
        assert edits_and_rejections(s, START + timedelta(days=1)) == []
    assert (edit.decision, edit.contact_id, edit.by, edit.what) == ("edited", dana, "U1", "first email")
    assert edit.after.startswith("Hi Dana,") and edit.before != edit.after
    assert (rejection.decision, rejection.contact_id, rejection.after) == ("rejected", sam, None)


def test_a_sentence_removed_three_times_becomes_a_suggestion_with_its_count():
    changes = [
        change(i, f"Hey P{i},\n\nNice office. We do coffee. Who else decides?",
               f"Hey P{i},\n\nNice office. We do coffee.")
        for i in range(3)
    ]  # fmt: skip
    lessons = suggest_lessons(changes)
    (removed,) = [x for x in lessons if x.kind == "sentence_removed"]
    assert (removed.count, removed.of, removed.example) == (3, 3, "Who else decides?")
    assert removed.message_ids == [0, 1, 2] and "3 of 3" in removed.text
    assert not suggest_lessons(changes[:2])


def test_added_sentences_greetings_and_length_are_noticed():
    changes = [
        change(i, f"Hey P{i},\n\nNice office.",
               f"Hi P{i},\n\nNice office. Free tasting for the whole team this month.")
        for i in range(3)
    ]  # fmt: skip
    kinds = {x.kind: x for x in suggest_lessons(changes)}
    assert kinds["sentence_added"].count == 3
    assert kinds["greeting"].example == 'from "hey" to "hi"' and kinds["greeting"].count == 3
    assert kinds["length"].count == 3 and "8 words longer" in kinds["length"].text


def test_one_draft_edited_twice_is_counted_once():
    c = change(1, "Hey P,\n\nNice office. Bye.", "Hey P,\n\nNice office.")
    assert suggest_lessons([c, c, c]) == []


def test_three_rejections_of_one_template_are_a_suggestion():
    (x,) = suggest_lessons([change(i, "Hey", None) for i in range(3)])
    assert (x.kind, x.count, x.example) == ("template_rejected", 3, "t-1@v1")
