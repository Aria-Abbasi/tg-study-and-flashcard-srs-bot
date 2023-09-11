"""Daily reminder job: due filtering, idempotency and failure isolation."""

from __future__ import annotations

from datetime import timedelta

from aiogram.methods import SendMessage

from bot import keyboards as kb
from scheduler.daily_review import DailyReviewJob, create_scheduler
from tests.conftest import NOW, OTHER_USER_ID, USER_ID
from tests.support import button_data, qa_seed


async def test_only_due_users_are_notified(services, bot, session, deck_factory) -> None:
    due_deck = await deck_factory(title="Due deck")
    await deck_factory(
        user_id=OTHER_USER_ID,
        title="Later deck",
        due_at=NOW + timedelta(days=1),
    )
    job = DailyReviewJob(services, bot)
    report = await job.run()
    assert report.due_users == 1
    assert report.sent == 1
    assert report.skipped == 0
    assert report.failed == 0

    texts = session.sent_texts()
    assert len(texts) == 1
    assert "Due deck" in texts[0]
    assert "2 cards due today" in texts[0]
    message = session.of_type(SendMessage)[0]
    start_data = button_data(message.reply_markup, "Review Due deck")
    parsed = kb.QuizStartCB.unpack(start_data)
    assert parsed.deck_id == due_deck.id
    assert parsed.mode == "due"

    scheduler = create_scheduler(services.settings, job)
    registered = scheduler.get_job("daily_review")
    assert registered is not None
    assert registered.id == "daily_review"
    assert registered.coalesce is True
    assert registered.max_instances == 1
    assert str(registered.trigger.timezone) == "UTC"
    assert registered.trigger.fields[5].name == "hour"


async def test_disallowed_user_is_not_reminded(make_services, bot, session) -> None:
    custom = make_services(allowed_user_ids=frozenset({USER_ID}))
    await custom.decks.create_deck(
        OTHER_USER_ID,
        "Removed deck",
        "lecture.txt",
        [qa_seed()],
        custom.now(),
    )
    job = DailyReviewJob(custom, bot)
    report = await job.run()
    assert report.due_users == 1
    assert report.sent == 0
    assert report.skipped == 1
    assert session.sent_texts() == []
    assert await custom.reminders.was_sent(OTHER_USER_ID, custom.now()) is False


async def test_reminder_is_sent_once_per_day(services, bot, session, clock, deck_factory) -> None:
    await deck_factory(title="Daily deck")
    job = DailyReviewJob(services, bot)
    first = await job.run()
    second = await job.run()
    assert first.sent == 1
    assert second.sent == 0
    assert second.skipped == 1
    assert len(session.sent_texts()) == 1
    assert await services.reminders.was_sent(USER_ID, services.now()) is True

    clock.advance(days=1)
    third = await job.run()
    assert third.sent == 1
    assert len(session.sent_texts()) == 2


class PartialBot:
    """Reminder sender that fails for one chat and records the rest."""

    def __init__(self, failing_user_id: int) -> None:
        self.failing_user_id = failing_user_id
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> None:
        if chat_id == self.failing_user_id:
            raise RuntimeError("telegram is unavailable for this chat")
        self.sent.append((chat_id, text))


async def test_per_user_failure_is_isolated(services, deck_factory) -> None:
    await deck_factory(title="Ada deck")
    await deck_factory(user_id=OTHER_USER_ID, title="Grace deck")
    failing_bot = PartialBot(USER_ID)
    job = DailyReviewJob(services, failing_bot)
    report = await job.run()
    assert report.due_users == 2
    assert report.failed == 1
    assert report.sent == 1
    assert len(failing_bot.sent) == 1
    assert failing_bot.sent[0][0] == OTHER_USER_ID
    assert "Grace deck" in failing_bot.sent[0][1]
    assert await services.reminders.was_sent(USER_ID, services.now()) is False
    assert await services.reminders.was_sent(OTHER_USER_ID, services.now()) is True
