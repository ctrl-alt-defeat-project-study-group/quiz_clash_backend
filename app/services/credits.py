"""
Coin & credit calculation, spending, and refill service.

Pricing model:
- Base cost per question depends on difficulty:
  * Foundational: 1.0 coin / question
  * Mixed:        1.5 coins / question
  * Advanced:     2.0 coins / question
- Text length surcharge:
  * Up to 3,000 characters: +0 coins
  * Each additional 3,000 characters: +1 coin
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

from app.core.errors import api_error
from app.db.models import CreditTransaction, User

DEFAULT_STARTING_COINS = 100.0
MONTHLY_BONUS_COINS = 20.0
MONTHLY_BONUS_COOLDOWN_DAYS = 30
TEXT_CHUNK_CHARS = 3000

DIFFICULTY_RATES: Dict[str, float] = {
    "Foundational": 1.0,
    "Mixed": 1.5,
    "Advanced": 2.0,
}

CREDIT_PACKS: List[Dict[str, Any]] = [
    {
        "id": "starter_25",
        "name": "Starter Pack",
        "coins": 25.0,
        "amount_mmk": 2500,
        "price_label": "2,500 MMK",
        "badge": None,
    },
    {
        "id": "study_60",
        "name": "Study Pack",
        "coins": 60.0,
        "amount_mmk": 5000,
        "price_label": "5,000 MMK",
        "badge": "Popular",
    },
    {
        "id": "pro_150",
        "name": "Pro Pack",
        "coins": 150.0,
        "amount_mmk": 10000,
        "price_label": "10,000 MMK",
        "badge": "Best Value",
    },
]

MMK_PER_COIN = 100

PAYMENT_METHODS: List[Dict[str, str]] = [
    {
        "id": "kbzpay",
        "name": "KBZPay",
        "account_name": "QuizClash Official",
        "account_number": "09-7700-11223",
    },
    {
        "id": "ayapay",
        "name": "AYA Pay",
        "account_name": "QuizClash Official",
        "account_number": "09-4400-55667",
    },
    {
        "id": "uabpay",
        "name": "UAB Pay",
        "account_name": "QuizClash Official",
        "account_number": "09-9900-88776",
    },
]

PAYMENT_METHOD_IDS = {m["id"] for m in PAYMENT_METHODS}

CREDIT_PACKS_BY_ID: Dict[str, Dict[str, Any]] = {p["id"]: p for p in CREDIT_PACKS}


def normalize_difficulty(difficulty: Optional[str]) -> str:
    if not difficulty:
        return "Mixed"
    cleaned = difficulty.strip().lower()
    if cleaned in ("foundational", "fundamental", "easy", "basic"):
        return "Foundational"
    if cleaned in ("advanced", "hard"):
        return "Advanced"
    return "Mixed"


def round_coins(value: float) -> float:
    return round(float(value), 1)


def calculate_quiz_coin_cost(
    question_count: int,
    difficulty: Optional[str] = "Mixed",
    text_chars: int = 0,
) -> Dict[str, Any]:
    """Calculate the exact coin cost for generating a quiz."""
    normalized_diff = normalize_difficulty(difficulty)
    rate = DIFFICULTY_RATES[normalized_diff]
    safe_count = max(1, int(question_count))
    safe_chars = max(0, int(text_chars))

    base_cost = round_coins(safe_count * rate)
    text_surcharge = float(max(0, (safe_chars - 1) // TEXT_CHUNK_CHARS)) if safe_chars > 0 else 0.0
    total_cost = round_coins(base_cost + text_surcharge)

    return {
        "question_count": safe_count,
        "difficulty": normalized_diff,
        "difficulty_rate": rate,
        "text_chars": safe_chars,
        "base_cost": base_cost,
        "text_surcharge": text_surcharge,
        "total_cost": total_cost,
    }


def ensure_sufficient_coins(user: User, required_coins: float) -> None:
    """Raise 402 INSUFFICIENT_COINS if user does not have enough coins."""
    balance = round_coins(user.coins if user.coins is not None else 0.0)
    needed = round_coins(required_coins)
    if balance + 1e-9 < needed:
        raise api_error(
            402,
            "INSUFFICIENT_COINS",
            f"Not enough coins. This quiz requires {needed:g} coins, but you only have {balance:g} coins.",
        )


def spend_coins(
    db: Session,
    user: User,
    amount: float,
    description: str,
    kind: str = "quiz_generate",
) -> CreditTransaction:
    """Deduct coins from user and record a transaction (caller commits)."""
    cost = round_coins(amount)
    ensure_sufficient_coins(user, cost)
    current_balance = round_coins(user.coins if user.coins is not None else 0.0)
    new_balance = round_coins(max(0.0, current_balance - cost))
    user.coins = new_balance

    tx = CreditTransaction(
        user_id=user.id,
        amount=-cost,
        balance_after=new_balance,
        kind=kind,
        description=description[:255],
    )
    db.add(tx)
    return tx


def add_coins(
    db: Session,
    user: User,
    amount: float,
    kind: str,
    description: str,
) -> CreditTransaction:
    """Add coins to user and record a transaction (caller commits)."""
    credit = round_coins(amount)
    current_balance = round_coins(user.coins if user.coins is not None else 0.0)
    new_balance = round_coins(current_balance + credit)
    user.coins = new_balance

    tx = CreditTransaction(
        user_id=user.id,
        amount=credit,
        balance_after=new_balance,
        kind=kind,
        description=description[:255],
    )
    db.add(tx)
    return tx


def get_monthly_bonus_status(
    db: Session, user_id: int
) -> Tuple[bool, Optional[datetime]]:
    """Return (available, next_available_at) for the user's monthly free 20-coin offer."""
    last_claim = (
        db.query(CreditTransaction)
        .filter(
            CreditTransaction.user_id == user_id,
            CreditTransaction.kind == "monthly_bonus",
        )
        .order_by(CreditTransaction.created_at.desc(), CreditTransaction.id.desc())
        .first()
    )
    if last_claim is None or last_claim.created_at is None:
        return True, None

    claimed_at = last_claim.created_at
    if claimed_at.tzinfo is None:
        claimed_at = claimed_at.replace(tzinfo=timezone.utc)
    next_at = claimed_at + timedelta(days=MONTHLY_BONUS_COOLDOWN_DAYS)
    now = datetime.now(timezone.utc)
    if now >= next_at:
        return True, None
    return False, next_at
