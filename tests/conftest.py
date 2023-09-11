"""Shared fixtures: fake Telegram session, services, dispatcher and builders.

Everything here is offline: Telegram traffic is recorded by RecordingSession and
model traffic goes through httpx.MockTransport.
"""

from __future__ import annotations

import itertools
import json
import random
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageReplyMarkup,
    EditMessageText,
    GetFile,
    GetMe,
    SendChatAction,
    SendDocument,
    SendMessage,
    SendPhoto,
    SetMyCommands,
)
from aiogram.types import CallbackQuery, Chat, Document, File, Message, Update, User

from analytics.charts import ChartRenderer
from bot.factory import create_dispatcher
from bot.services import Services
from config import Settings
from db.card_store import CardStore
from db.database import Database
from db.deck_store import DeckStore
from db.models import CardSeed, Deck
from db.quiz_store import QuizStore
from db.reminder_store import ReminderStore
from nlp.card_generator import CardGenerator
from services.llm import AsyncLLMClient
from time_utils import to_iso

BOT_TOKEN = "123456789:" + "A" * 35
USER_ID = 111
OTHER_USER_ID = 222
OUTSIDER_ID = 333
CHAT_ID = 111
NOW = datetime(2025, 3, 10, 9, 0, tzinfo=UTC)

USER = User(id=USER_ID, is_bot=False, first_name="Ada", username="ada")
OTHER_USER = User(id=OTHER_USER_ID, is_bot=False, first_name="Grace", username="grace")
OUTSIDER = User(id=OUTSIDER_ID, is_bot=False, first_name="Mallory", username="mallory")
CHAT = Chat(id=CHAT_ID, type="private")

DEFAULT_LLM_CARDS: list[dict[str, Any]] = [
    {
        "kind": "qa",
        "question": "Which organelle produces ATP in eukaryotic cells?",
        "answer": "The mitochondrion",
        "explanation": "Oxidative phosphorylation happens on the inner membrane.",
    },
    {
        "kind": "mcq",
        "question": "Which molecule carries the genetic code in cells?",
        "answer": "DNA",
        "explanation": "DNA stores inherited information.",
        "options": ["Protein", "DNA", "Lipid", "Glucose"],
        "correct_index": 1,
    },
]


class RecordingSession(BaseSession):
    """Telegram Bot API session that records outgoing methods and answers locally."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[Any] = []
        self.stream_payload: bytes = b""
        self._message_id = 500
        self.bot_user = User(
            id=999, is_bot=True, first_name="Fixture Bot", username="fixture_bot"
        )

    async def make_request(
        self, bot: Bot, method: Any, timeout: int | None = None
    ) -> Any:
        self.requests.append(method)
        if isinstance(method, GetMe):
            return self.bot_user
        if isinstance(method, GetFile):
            return File(
                file_id="file-1",
                file_unique_id="uniq-1",
                file_size=len(self.stream_payload),
                file_path="documents/file-1",
            )
        if isinstance(method, (SendMessage, EditMessageText, SendPhoto, SendDocument)):
            self._message_id += 1
            chat_id = getattr(method, "chat_id", None)
            chat = Chat(id=int(chat_id), type="private") if chat_id is not None else CHAT
            return Message(
                message_id=self._message_id,
                date=NOW,
                chat=chat,
                text=getattr(method, "text", None),
                caption=getattr(method, "caption", None),
                reply_markup=getattr(method, "reply_markup", None),
            )
        if isinstance(
            method,
            (
                AnswerCallbackQuery,
                SendChatAction,
                DeleteMessage,
                EditMessageReplyMarkup,
                SetMyCommands,
            ),
        ):
            return True
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ):
        for start in range(0, len(self.stream_payload), chunk_size):
            yield self.stream_payload[start : start + chunk_size]
        if not self.stream_payload:
            yield b""

    async def close(self) -> None:
        return None

    def of_type(self, method_type: Any) -> list[Any]:
        return [request for request in self.requests if isinstance(request, method_type)]

    def sent_texts(self) -> list[str]:
        return [request.text for request in self.of_type(SendMessage)]

    def edited_texts(self) -> list[str]:
        return [request.text for request in self.of_type(EditMessageText)]

    def sent_photos(self) -> list[Any]:
        return self.of_type(SendPhoto)

    def callbacks_answered(self) -> list[AnswerCallbackQuery]:
        return self.of_type(AnswerCallbackQuery)


class MutableClock:
    """Injectable clock so schedulers and due dates stay deterministic."""

    def __init__(self, start: datetime = NOW) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: int) -> datetime:
        self.current += timedelta(**kwargs)
        return self.current


def make_message(
    text: str | None = None,
    *,
    user: User = USER,
    message_id: int = 1,
    chat: Chat = CHAT,
) -> Message:
    return Message(message_id=message_id, date=NOW, chat=chat, from_user=user, text=text)


def message_update(
    text: str,
    *,
    user: User = USER,
    message_id: int = 1,
    update_id: int = 1,
) -> Update:
    return Update(
        update_id=update_id,
        message=make_message(text, user=user, message_id=message_id),
    )


def make_document(
    filename: str,
    payload: bytes,
    *,
    file_id: str = "file-1",
) -> Document:
    suffixes = {".pdf": "application/pdf", ".md": "text/markdown", ".txt": "text/plain"}
    return Document(
        file_id=file_id,
        file_unique_id=f"unique-{file_id}",
        file_name=filename,
        mime_type=suffixes.get(Path(filename).suffix.lower(), "application/octet-stream"),
        file_size=len(payload),
    )


def document_update(
    document: Document,
    *,
    user: User = USER,
    message_id: int = 2,
    update_id: int = 2,
    caption: str | None = None,
) -> Update:
    message = Message(
        message_id=message_id,
        date=NOW,
        chat=CHAT,
        from_user=user,
        document=document,
        caption=caption,
    )
    return Update(update_id=update_id, message=message)


def callback_update(
    data: str,
    *,
    user: User = USER,
    message_id: int = 10,
    update_id: int = 20,
    message_text: str = "Previous message",
) -> Update:
    message = Message(
        message_id=message_id,
        date=NOW,
        chat=CHAT,
        from_user=user,
        text=message_text,
    )
    callback = CallbackQuery(
        id=f"callback-{update_id}",
        from_user=user,
        chat_instance="test-chat-instance",
        message=message,
        data=data,
    )
    return Update(update_id=update_id, callback_query=callback)


async def feed(dispatcher: Dispatcher, bot: Bot, update: Update) -> None:
    await dispatcher.feed_update(bot, update)


def llm_response(content: str, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


def chat_completion(cards: list[dict[str, Any]]) -> httpx.Response:
    return llm_response(json.dumps({"cards": cards}))


async def no_sleep(_delay: float) -> None:
    return None



@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token=BOT_TOKEN,
        allowed_user_ids=frozenset({USER_ID, OTHER_USER_ID}),
        database_path=tmp_path / "study.db",
        openai_base_url="https://llm.test/v1",
        openai_api_key="test-key",
        openai_model="study-model",
        review_hour=9,
        review_minute=0,
        timezone="UTC",
        max_cards_per_document=5,
        max_upload_bytes=200_000,
        llm_timeout_seconds=5.0,
        llm_max_retries=3,
        log_level="DEBUG",
        log_json=False,
        environment="test",
    )


@pytest.fixture
def clock() -> MutableClock:
    return MutableClock(NOW)


@pytest_asyncio.fixture
async def database(settings: Settings):
    db = Database(settings.database_path)
    await db.initialize()
    yield db
    await db.close()


@pytest.fixture
def make_llm():
    def factory(
        handler: Callable[[httpx.Request], httpx.Response],
        *,
        max_retries: int = 3,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> AsyncLLMClient:
        return AsyncLLMClient(
            "https://llm.test/v1",
            "test-key",
            "study-model",
            timeout=5.0,
            max_retries=max_retries,
            transport=httpx.MockTransport(handler),
            sleep=sleep or no_sleep,
            rng=random.Random(7),
        )

    return factory


@pytest.fixture
def default_llm_handler() -> Callable[[httpx.Request], httpx.Response]:
    def handler(_request: httpx.Request) -> httpx.Response:
        return chat_completion(DEFAULT_LLM_CARDS)

    return handler


@pytest_asyncio.fixture
async def make_services(
    settings: Settings,
    database: Database,
    clock: MutableClock,
    make_llm,
):
    clients: list[AsyncLLMClient] = []

    def factory(
        *,
        llm_handler: Callable[[httpx.Request], httpx.Response] | None = None,
        llm: AsyncLLMClient | None = None,
        allowed_user_ids: frozenset[int] | None = None,
        generator: CardGenerator | None = None,
    ) -> Services:
        effective = settings
        if allowed_user_ids is not None:
            effective = replace(settings, allowed_user_ids=allowed_user_ids)
        client = llm
        if client is None:
            client = make_llm(
                llm_handler or (lambda _request: chat_completion(DEFAULT_LLM_CARDS))
            )
        clients.append(client)
        return Services(
            settings=effective,
            decks=DeckStore(database),
            cards=CardStore(database),
            quizzes=QuizStore(database),
            reminders=ReminderStore(database),
            generator=generator
            or CardGenerator(client, max_cards=effective.max_cards_per_document),
            charts=ChartRenderer(),
            clock=clock,
        )

    yield factory
    for client in clients:
        await client.close()


@pytest_asyncio.fixture
async def services(make_services) -> Services:
    return make_services()


@pytest_asyncio.fixture
async def dispatcher(services: Services) -> Dispatcher:
    return create_dispatcher(services)


@pytest.fixture
def bot() -> Bot:
    return Bot(token=BOT_TOKEN, session=RecordingSession())


@pytest.fixture
def session(bot: Bot) -> RecordingSession:
    assert isinstance(bot.session, RecordingSession)
    return bot.session


@pytest_asyncio.fixture
async def deck_factory(services: Services, database: Database, clock: MutableClock):
    counter = itertools.count(1)

    async def factory(
        *,
        user_id: int = USER_ID,
        title: str | None = None,
        cards: list[CardSeed] | None = None,
        due_at: datetime | None = None,
    ) -> Deck:
        index = next(counter)
        deck_cards = cards or [
            CardSeed(
                question=f"Which organelle produces ATP in sample {index}?",
                answer="The mitochondrion",
                explanation="Oxidative phosphorylation happens on the inner membrane.",
                kind="qa",
            ),
            CardSeed(
                question=f"Which molecule stores the genetic code in sample {index}?",
                answer="DNA",
                explanation="DNA carries inherited information.",
                kind="qa",
            ),
        ]
        deck = await services.decks.create_deck(
            user_id,
            title or f"Deck {index}",
            "lecture.txt",
            deck_cards,
            clock.current,
        )
        if due_at is not None:
            for card in await services.decks.deck_cards(deck.id, limit=100):
                await database.execute_update(
                    "UPDATE cards SET due_at = ? WHERE id = ?",
                    (to_iso(due_at), card.id),
                )
        return await services.decks.get_deck(deck.id) or deck

    return factory


@pytest.fixture
def set_due(database: Database):
    async def apply(card_id: str, when: datetime) -> None:
        await database.execute_update(
            "UPDATE cards SET due_at = ? WHERE id = ?", (to_iso(when), card_id)
        )

    return apply


@pytest.fixture
def count_rows(database: Database):
    async def count(table: str, where: str = "", params: tuple[Any, ...] = ()) -> int:
        sql = f"SELECT COUNT(*) AS total FROM {table}"
        if where:
            sql += f" WHERE {where}"
        row = await database.fetch_one(sql, params)
        return int(row["total"]) if row is not None else 0

    return count
