"""
API routes for user coin balance, credit top-up packs, monthly free coins,
and Myanmar bank payment requests (KBZPay, AYA Pay, UAB Pay) with admin review.
"""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session, selectinload

from app.core.deps import get_current_user, require_admin
from app.core.errors import api_error
from app.db.models import CreditTransaction, PaymentRequest, User
from app.db.session import get_db
from app.schemas.credits import (
    CreditActionResponse,
    CreditTopUpRequest,
    CreditsOverviewResponse,
    PaymentRequestCreate,
    PaymentRequestResponse,
    PaymentReviewAction,
)
from app.services.credits import (
    CREDIT_PACKS,
    CREDIT_PACKS_BY_ID,
    MMK_PER_COIN,
    MONTHLY_BONUS_COINS,
    PAYMENT_METHODS,
    add_coins,
    get_monthly_bonus_status,
    round_coins,
)

router = APIRouter()

MAX_RECEIPT_IMAGE_CHARS = 4_500_000  # ~3MB base64 data URL


def _serialize_payment_request(req: PaymentRequest) -> dict:
    return {
        "id": req.id,
        "user_id": req.user_id,
        "user_email": req.user.email if req.user else None,
        "user_display_name": req.user.display_name if req.user else None,
        "provider": req.provider,
        "coins": round_coins(req.coins),
        "amount_mmk": req.amount_mmk,
        "sender_name": req.sender_name,
        "sender_phone": req.sender_phone,
        "transaction_id": req.transaction_id,
        "receipt_image": req.receipt_image,
        "note": req.note,
        "status": req.status,
        "admin_note": req.admin_note,
        "reviewed_by": req.reviewed_by,
        "reviewed_at": req.reviewed_at,
        "created_at": req.created_at,
    }


@router.get("/credits", response_model=CreditsOverviewResponse)
def get_credits_overview(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return current coin balance, payment methods, credit packs, monthly bonus status, and recent transactions."""
    available, next_at = get_monthly_bonus_status(db, current_user.id)
    transactions = (
        db.query(CreditTransaction)
        .filter(CreditTransaction.user_id == current_user.id)
        .order_by(CreditTransaction.created_at.desc(), CreditTransaction.id.desc())
        .limit(20)
        .all()
    )
    return {
        "coins": round_coins(current_user.coins if current_user.coins is not None else 0.0),
        "monthly_bonus_amount": MONTHLY_BONUS_COINS,
        "monthly_bonus_available": available,
        "next_monthly_bonus_at": next_at,
        "mmk_per_coin": MMK_PER_COIN,
        "payment_methods": PAYMENT_METHODS,
        "packs": CREDIT_PACKS,
        "transactions": transactions,
    }


@router.post("/credits/topup", response_model=CreditActionResponse)
def topup_credits(
    payload: CreditTopUpRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Refill coins by redeeming a credit pack."""
    pack = CREDIT_PACKS_BY_ID.get(payload.pack_id)
    if pack is None:
        raise api_error(404, "CREDIT_PACK_NOT_FOUND", "Selected credit pack was not found.")

    tx = add_coins(
        db=db,
        user=current_user,
        amount=pack["coins"],
        kind="topup",
        description=f"Credit top-up: {pack['name']} (+{pack['coins']:g} coins)",
    )
    db.commit()
    db.refresh(current_user)
    db.refresh(tx)

    return {
        "coins": round_coins(current_user.coins),
        "added": pack["coins"],
        "message": f"Added {pack['coins']:g} coins from {pack['name']}.",
        "transaction": tx,
    }


@router.post("/credits/monthly-bonus", response_model=CreditActionResponse)
def claim_monthly_bonus(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Claim the free monthly 20-coin offer (once per month / 30 days)."""
    available, _ = get_monthly_bonus_status(db, current_user.id)
    if not available:
        raise api_error(
            429,
            "MONTHLY_BONUS_CLAIMED",
            "You have already claimed your monthly free 20 coins. Please come back next month.",
        )

    tx = add_coins(
        db=db,
        user=current_user,
        amount=MONTHLY_BONUS_COINS,
        kind="monthly_bonus",
        description=f"Monthly free coin offer (+{MONTHLY_BONUS_COINS:g} coins)",
    )
    db.commit()
    db.refresh(current_user)
    db.refresh(tx)

    return {
        "coins": round_coins(current_user.coins),
        "added": MONTHLY_BONUS_COINS,
        "message": f"Claimed {MONTHLY_BONUS_COINS:g} free monthly coins.",
        "transaction": tx,
    }


@router.post(
    "/credits/payment-requests",
    response_model=PaymentRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_payment_request(
    payload: PaymentRequestCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Submit a KBZPay / AYA Pay / UAB Pay payment slip for admin verification."""
    clean_tx_id = payload.transaction_id.strip()
    existing = (
        db.query(PaymentRequest)
        .filter(PaymentRequest.transaction_id == clean_tx_id)
        .first()
    )
    if existing is not None:
        raise api_error(
            409,
            "DUPLICATE_TRANSACTION_ID",
            "This transaction ID has already been submitted. Please check your receipt.",
        )

    receipt_image = payload.receipt_image
    if receipt_image:
        if len(receipt_image) > MAX_RECEIPT_IMAGE_CHARS:
            raise api_error(
                413,
                "FILE_TOO_LARGE",
                "Receipt image is too large. Please upload an image under 3 MB.",
            )
        if not receipt_image.startswith("data:image/"):
            raise api_error(
                422,
                "VALIDATION_ERROR",
                "Receipt must be a valid image file (PNG, JPG, or WebP).",
            )

    req = PaymentRequest(
        user_id=current_user.id,
        provider=payload.provider,
        coins=round_coins(payload.coins),
        amount_mmk=int(payload.amount_mmk),
        sender_name=payload.sender_name.strip(),
        sender_phone=payload.sender_phone.strip(),
        transaction_id=clean_tx_id,
        receipt_image=receipt_image,
        note=payload.note.strip() if payload.note and payload.note.strip() else None,
        status="pending",
    )
    db.add(req)
    db.commit()
    db.refresh(req)
    req.user = current_user
    return _serialize_payment_request(req)


@router.get("/credits/payment-requests", response_model=List[PaymentRequestResponse])
def list_my_payment_requests(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List the authenticated user's own payment requests."""
    rows = (
        db.query(PaymentRequest)
        .options(selectinload(PaymentRequest.user))
        .filter(PaymentRequest.user_id == current_user.id)
        .order_by(PaymentRequest.created_at.desc(), PaymentRequest.id.desc())
        .limit(50)
        .all()
    )
    return [_serialize_payment_request(r) for r in rows]


@router.get("/admin/payment-requests", response_model=List[PaymentRequestResponse])
def admin_list_payment_requests(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Admin: list all user payment requests (optionally filtered by status)."""
    query = db.query(PaymentRequest).options(selectinload(PaymentRequest.user))
    if status_filter in ("pending", "approved", "rejected"):
        query = query.filter(PaymentRequest.status == status_filter)
    rows = (
        query.order_by(PaymentRequest.created_at.desc(), PaymentRequest.id.desc())
        .limit(100)
        .all()
    )
    return [_serialize_payment_request(r) for r in rows]


@router.post(
    "/admin/payment-requests/{request_id}/approve",
    response_model=PaymentRequestResponse,
)
def admin_approve_payment_request(
    request_id: int,
    payload: Optional[PaymentReviewAction] = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Admin: approve a pending payment request and credit coins to the user."""
    req = (
        db.query(PaymentRequest)
        .options(selectinload(PaymentRequest.user))
        .filter(PaymentRequest.id == request_id)
        .first()
    )
    if req is None:
        raise api_error(404, "PAYMENT_REQUEST_NOT_FOUND", "Payment request not found.")
    if req.status != "pending":
        raise api_error(
            400,
            "PAYMENT_ALREADY_REVIEWED",
            f"Payment request has already been {req.status}.",
        )

    target_user = req.user
    if target_user is None:
        raise api_error(404, "USER_NOT_FOUND", "Target user not found.")

    provider_label = {
        "kbzpay": "KBZPay",
        "ayapay": "AYA Pay",
        "uabpay": "UAB Pay",
    }.get(req.provider, req.provider.upper())

    add_coins(
        db=db,
        user=target_user,
        amount=req.coins,
        kind="topup",
        description=f"{provider_label} credit purchase (+{req.coins:g} coins · {req.amount_mmk:,} MMK · Tx {req.transaction_id})",
    )
    req.status = "approved"
    req.reviewed_by = admin.id
    req.reviewed_at = datetime.now(timezone.utc)
    if payload and payload.admin_note and payload.admin_note.strip():
        req.admin_note = payload.admin_note.strip()

    db.commit()
    db.refresh(req)
    return _serialize_payment_request(req)


@router.post(
    "/admin/payment-requests/{request_id}/reject",
    response_model=PaymentRequestResponse,
)
def admin_reject_payment_request(
    request_id: int,
    payload: Optional[PaymentReviewAction] = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Admin: reject a pending payment request without crediting coins."""
    req = (
        db.query(PaymentRequest)
        .options(selectinload(PaymentRequest.user))
        .filter(PaymentRequest.id == request_id)
        .first()
    )
    if req is None:
        raise api_error(404, "PAYMENT_REQUEST_NOT_FOUND", "Payment request not found.")
    if req.status != "pending":
        raise api_error(
            400,
            "PAYMENT_ALREADY_REVIEWED",
            f"Payment request has already been {req.status}.",
        )

    req.status = "rejected"
    req.reviewed_by = admin.id
    req.reviewed_at = datetime.now(timezone.utc)
    if payload and payload.admin_note and payload.admin_note.strip():
        req.admin_note = payload.admin_note.strip()

    db.commit()
    db.refresh(req)
    return _serialize_payment_request(req)
