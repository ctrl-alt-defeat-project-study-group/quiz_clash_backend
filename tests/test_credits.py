"""
Tests for coin pricing, quiz generation coin enforcement, and credit refills.
"""
from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.db.models import Quiz, User
from app.db.session import Base, SessionLocal, engine
from app.main import app
from app.services.credits import calculate_quiz_coin_cost


@pytest.fixture(autouse=True)
def _reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


def _create_verified_user(email: str, coins: float | None = None) -> User:
    db = SessionLocal()
    try:
        user = User(
            email=email,
            password_hash=hash_password("Pass1234!"),
            display_name="Coin Tester",
            role="user",
            is_active=True,
            email_verified_at=datetime.now(timezone.utc),
            **({"coins": coins} if coins is not None else {}),
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    finally:
        db.close()


def test_new_user_starts_with_100_coins():
    user = _create_verified_user("starter100@example.com")
    assert user.coins == 100.0


def _sample_csv(rows: int = 10) -> bytes:
    lines = ["term,definition"]
    for i in range(1, rows + 1):
        lines.append(f"Term {i},Definition for concept number {i}")
    return "\n".join(lines).encode("utf-8")


def test_coin_cost_formula():
    assert calculate_quiz_coin_cost(10, "Foundational", 500)["total_cost"] == 10.0
    assert calculate_quiz_coin_cost(10, "Mixed", 500)["total_cost"] == 15.0
    assert calculate_quiz_coin_cost(15, "Mixed", 500)["total_cost"] == 22.5
    assert calculate_quiz_coin_cost(10, "Advanced", 500)["total_cost"] == 20.0
    # Text surcharge: +1 per extra 3,000 chars
    assert calculate_quiz_coin_cost(10, "Foundational", 3000)["total_cost"] == 10.0
    assert calculate_quiz_coin_cost(10, "Foundational", 3001)["total_cost"] == 11.0
    assert calculate_quiz_coin_cost(10, "Advanced", 6500)["total_cost"] == 22.0


def test_quiz_generation_deducts_coins_and_blocks_when_out():
    user = _create_verified_user("coin_block@example.com", coins=10.0)
    with TestClient(app) as client:
        client.cookies.set(
            settings.ACCESS_COOKIE_NAME, create_access_token(user.id, user.role)
        )

        # 10 questions at Mixed = 15 coins > 10 balance -> must fail with 402
        blocked = client.post(
            "/api/v1/quizzes",
            files={"file": ("notes.csv", _sample_csv(10), "text/csv")},
            data={"title": "Too Expensive", "question_count": "10", "difficulty": "Mixed"},
        )
        assert blocked.status_code == 402
        assert blocked.json()["detail"]["code"] == "INSUFFICIENT_COINS"

        # Verify no quiz was created
        db = SessionLocal()
        try:
            assert db.query(Quiz).filter(Quiz.owner_id == user.id).count() == 0
        finally:
            db.close()

        # 5 questions at Foundational = 5 coins <= 10 balance -> succeeds
        ok = client.post(
            "/api/v1/quizzes",
            files={"file": ("notes.csv", _sample_csv(10), "text/csv")},
            data={"title": "Affordable", "question_count": "5", "difficulty": "Foundational"},
        )
        assert ok.status_code == 201

        overview = client.get("/api/v1/credits").json()
        assert overview["coins"] == 5.0
        assert overview["transactions"][0]["kind"] == "quiz_generate"
        assert overview["transactions"][0]["amount"] == -5.0


def test_credit_topup_and_monthly_bonus():
    user = _create_verified_user("coin_refill@example.com", coins=0.0)
    with TestClient(app) as client:
        client.cookies.set(
            settings.ACCESS_COOKIE_NAME, create_access_token(user.id, user.role)
        )

        # Monthly bonus works once (+20 coins), then blocks with 429
        bonus1 = client.post("/api/v1/credits/monthly-bonus")
        assert bonus1.status_code == 200
        assert bonus1.json()["coins"] == 20.0
        assert bonus1.json()["added"] == 20.0

        bonus2 = client.post("/api/v1/credits/monthly-bonus")
        assert bonus2.status_code == 429
        assert bonus2.json()["detail"]["code"] == "MONTHLY_BONUS_CLAIMED"

        # Top-up pack adds coins
        topup = client.post("/api/v1/credits/topup", json={"pack_id": "study_60"})
        assert topup.status_code == 200
        assert topup.json()["coins"] == 80.0
        assert topup.json()["added"] == 60.0


def test_myanmar_payment_request_and_admin_approval():
    buyer = _create_verified_user("buyer@example.com", coins=10.0)
    db = SessionLocal()
    try:
        admin = User(
            email="admin_pay@example.com",
            password_hash=hash_password("Pass1234!"),
            display_name="Admin Reviewer",
            role="admin",
            is_active=True,
            email_verified_at=datetime.now(timezone.utc),
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)
    finally:
        db.close()

    with TestClient(app) as client:
        client.cookies.set(
            settings.ACCESS_COOKIE_NAME, create_access_token(buyer.id, buyer.role)
        )
        res = client.post(
            "/api/v1/credits/payment-requests",
            json={
                "provider": "kbzpay",
                "coins": 60,
                "amount_mmk": 5000,
                "sender_name": "Ko Mg",
                "sender_phone": "09-123456789",
                "transaction_id": "KBZ-998877",
                "note": "Study pack",
            },
        )
        assert res.status_code == 201
        req_id = res.json()["id"]
        assert res.json()["status"] == "pending"

        # Duplicate transaction ID must be rejected with 409
        dup = client.post(
            "/api/v1/credits/payment-requests",
            json={
                "provider": "kbzpay",
                "coins": 60,
                "amount_mmk": 5000,
                "sender_name": "Ko Mg",
                "sender_phone": "09-123456789",
                "transaction_id": "KBZ-998877",
            },
        )
        assert dup.status_code == 409
        assert dup.json()["detail"]["code"] == "DUPLICATE_TRANSACTION_ID"

        # Non-admin cannot view admin payment requests
        forbidden = client.get("/api/v1/admin/payment-requests")
        assert forbidden.status_code == 403

        # Switch to admin and approve
        client.cookies.set(
            settings.ACCESS_COOKIE_NAME, create_access_token(admin.id, admin.role)
        )
        listed = client.get("/api/v1/admin/payment-requests?status=pending")
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert listed.json()[0]["user_email"] == "buyer@example.com"

        approved = client.post(
            f"/api/v1/admin/payment-requests/{req_id}/approve",
            json={"admin_note": "Verified on KBZPay"},
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"

        # Buyer now has 10 + 60 = 70 coins
        client.cookies.set(
            settings.ACCESS_COOKIE_NAME, create_access_token(buyer.id, buyer.role)
        )
        overview = client.get("/api/v1/credits").json()
        assert overview["coins"] == 70.0
