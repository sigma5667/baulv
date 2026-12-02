"""Stripe vorbereiten: §132-BAO-Zuordnung, Webhook-Idempotenz, UID (2026-12)

Revision ID: 034
Revises: 033
Create Date: 2026-12-02

* Tabelle ``billing_retention`` — frühere Konto-ID ↔ Stripe-Kunde,
  7 Jahre nach Kontolöschung (§132 BAO), ohne E-Mail/Name.
* Tabelle ``stripe_webhook_events`` — verarbeitete Event-IDs.
* ``users.stripe_subscription_status``, ``users.stripe_status_updated_at``,
  ``users.vat_id``.

Idempotent; Downgrade entfernt Tabellen und Spalten.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "034"
down_revision: Union[str, None] = "033"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_USER_COLUMNS = (
    sa.Column("stripe_subscription_status", sa.String(30), nullable=True),
    sa.Column("stripe_status_updated_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("vat_id", sa.String(20), nullable=True),
)


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    existing = {c["name"] for c in insp.get_columns("users")}
    for col in _USER_COLUMNS:
        if col.name not in existing:
            op.add_column("users", col.copy())

    if not insp.has_table("billing_retention"):
        op.create_table(
            "billing_retention",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("former_user_id", sa.Uuid(), nullable=False),
            sa.Column("stripe_customer_id", sa.String(255), nullable=False),
            sa.Column("stripe_subscription_id", sa.String(255), nullable=True),
            sa.Column("last_plan", sa.String(50), nullable=True),
            sa.Column("account_deleted_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("retain_until", sa.Date(), nullable=False),
        )
        op.create_index(
            "ix_billing_retention_former_user_id", "billing_retention", ["former_user_id"]
        )
        op.create_index(
            "ix_billing_retention_stripe_customer_id",
            "billing_retention",
            ["stripe_customer_id"],
        )

    if not insp.has_table("stripe_webhook_events"):
        op.create_table(
            "stripe_webhook_events",
            sa.Column("event_id", sa.String(255), primary_key=True),
            sa.Column("event_type", sa.String(100), nullable=False),
            sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if insp.has_table("stripe_webhook_events"):
        op.drop_table("stripe_webhook_events")
    if insp.has_table("billing_retention"):
        op.drop_table("billing_retention")
    existing = {c["name"] for c in insp.get_columns("users")}
    for col in reversed(_USER_COLUMNS):
        if col.name in existing:
            op.drop_column("users", col.name)
