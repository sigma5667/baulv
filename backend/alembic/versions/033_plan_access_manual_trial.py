"""Zugang ohne Stripe: Test-Ende + Freischaltung von Hand (2026-12)

Revision ID: 033
Revises: 032
Create Date: 2026-12-01

Neue Spalten auf ``users``:

* ``trial_ends_at``    — Ende des 14-Tage-Tests (nur neue Konten).
* ``manual_plan``      — von Hand freigeschalteter Plan (Rechnung GmbH).
* ``manual_paid_until``— "bezahlt bis" (Datum, einschließlich).
* ``manual_plan_note`` — Notiz, z. B. Rechnungsnummer.

Außerdem: Standardwert von ``subscription_plan`` für NEUE Zeilen von
'basis' auf 'free'. Bestehende Konten werden NICHT geändert — wer heute
'basis' hat, behält es (Entscheidung beim Betreiber, siehe Bericht).

Idempotent (Spalten werden nur angelegt, wenn sie fehlen). Downgrade
entfernt die Spalten und setzt den alten Standardwert zurück.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "033"
down_revision: Union[str, None] = "032"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_COLUMNS = (
    sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("manual_plan", sa.String(50), nullable=True),
    sa.Column("manual_paid_until", sa.Date(), nullable=True),
    sa.Column("manual_plan_note", sa.String(255), nullable=True),
)


def _existing_columns() -> set[str]:
    bind = op.get_bind()
    return {c["name"] for c in sa.inspect(bind).get_columns("users")}


def upgrade() -> None:
    existing = _existing_columns()
    for col in _COLUMNS:
        if col.name not in existing:
            op.add_column("users", col.copy())
    op.alter_column("users", "subscription_plan", server_default="free")


def downgrade() -> None:
    existing = _existing_columns()
    for col in reversed(_COLUMNS):
        if col.name in existing:
            op.drop_column("users", col.name)
    op.alter_column("users", "subscription_plan", server_default="basis")
