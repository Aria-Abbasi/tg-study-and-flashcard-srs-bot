"""Finite-state machine states for upload and quiz flows."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class UploadDocument(StatesGroup):
    waiting_file = State()
    preview = State()
    creating = State()


class QuizStates(StatesGroup):
    previewing_answer = State()
    awaiting_rating = State()
    mcq_answering = State()
    finished = State()
