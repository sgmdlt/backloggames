"""Validation and atomic application of changes from the marking dialog."""
import sqlite3
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from backlog import db

MARKING_FIELDS = ("hype", "status", "hours_override", "score_override", "started_override", "hw_override")


class MarkingValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    hype: Literal["Low", "Medium", "High"] | None = None
    status: Literal["backlog", "online", "done", "dropped", "ignored"] | None = None
    hours_override: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    score_override: Annotated[int, Field(ge=0, le=100)] | None = None
    started_override: bool | None = None
    hw_override: Literal["runs", "no"] | None = None


class MarkingEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: PositiveInt
    before: dict[str, str | bool | int | float | None]
    after: MarkingValues


def apply_marking(conn: sqlite3.Connection, edits: list[MarkingEdit]) -> None:
    if len({edit.id for edit in edits}) != len(edits):
        raise HTTPException(422, "Игра повторяется в списке изменений.")

    def changes():
        for edit in edits:
            after = edit.after.model_dump(exclude_unset=True)
            if edit.before.keys() != after.keys() or ("status" in after and after["status"] is None):
                raise HTTPException(422, "Некорректные поля разметки.")
            game = db.get(conn, edit.id)
            if game is None:
                raise HTTPException(409, "Одна из игр больше не доступна в текущей библиотеке.")
            names = []
            for field, value in after.items():
                current = getattr(game, field)
                if current == value:
                    continue
                if current != edit.before[field]:
                    raise HTTPException(409, f"«{game.title}» уже изменена. Откройте разметку заново.")
                setattr(game, field, value)
                names.append(field)
            if "status" in names:
                game.auto_status = False
                names.append("auto_status")
            if names:
                yield game, names

    # The generator is evaluated inside update_many's transaction.
    db.update_many(conn, changes())
