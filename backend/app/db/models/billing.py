"""Abrechnung (2026-12): §132-BAO-Aufbewahrung + Stripe-Webhook-Protokoll.

``billing_retention``
    Wird beim Löschen eines Kontos geschrieben, das einen Stripe-Kunden
    hatte. Hält NUR die Zuordnung "frühere Konto-ID ↔ Stripe-Kunde"
    (keine E-Mail, kein Name), damit sich Rechnungen bei Stripe auch
    nach der Löschung 7 Jahre lang einem Vorgang zuordnen lassen
    (§132 BAO; Art. 17 Abs. 3 lit. b DSGVO). Die frühere Konto-ID ist
    ein Pseudonym — die ``users``-Zeile existiert nicht mehr, das
    Audit-Log hat seine Verweise per ``ON DELETE SET NULL`` verloren.
    Der Nachtlauf löscht Zeilen nach ``retain_until``.

``stripe_webhook_events``
    Ein Eintrag je verarbeitetem Stripe-Event (ID ist Primärschlüssel).
    Stripe schickt Events mindestens einmal, gelegentlich doppelt — ein
    bekanntes Event wird nicht erneut angewandt.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BillingRetention(Base):
    __tablename__ = "billing_retention"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    former_user_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    stripe_customer_id: Mapped[str] = mapped_column(
        String(255), nullable=False, index=True
    )
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(255))
    last_plan: Mapped[str | None] = mapped_column(String(50))
    account_deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    retain_until: Mapped[date] = mapped_column(Date, nullable=False)


class StripeWebhookEvent(Base):
    __tablename__ = "stripe_webhook_events"

    event_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
