"""
Pydantic schemas for coins, credit refills, and Myanmar bank payment requests.
"""
from datetime import datetime
from typing import List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class CreditPackResponse(BaseModel):
    id: str
    name: str
    coins: float
    amount_mmk: int = 0
    price_label: str
    badge: Optional[str] = None


class PaymentMethodInfo(BaseModel):
    id: Literal["kbzpay", "ayapay", "uabpay"]
    name: str
    account_name: str
    account_number: str


class CreditTransactionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    amount: float
    balance_after: float
    kind: str
    description: str
    created_at: Optional[datetime] = None


class CreditsOverviewResponse(BaseModel):
    coins: float
    monthly_bonus_amount: float
    monthly_bonus_available: bool
    next_monthly_bonus_at: Optional[datetime] = None
    mmk_per_coin: int
    payment_methods: List[PaymentMethodInfo]
    packs: List[CreditPackResponse]
    transactions: List[CreditTransactionResponse]


class CreditTopUpRequest(BaseModel):
    pack_id: str = Field(..., min_length=1, max_length=64)


class CreditActionResponse(BaseModel):
    coins: float
    added: float
    message: str
    transaction: CreditTransactionResponse


class PaymentRequestCreate(BaseModel):
    provider: Literal["kbzpay", "ayapay", "uabpay"]
    coins: float = Field(..., ge=10, le=10000)
    amount_mmk: int = Field(..., ge=500, le=10000000)
    sender_name: str = Field(..., min_length=1, max_length=120)
    sender_phone: str = Field(..., min_length=5, max_length=40)
    transaction_id: str = Field(..., min_length=4, max_length=120)
    receipt_image: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=255)


class PaymentRequestResponse(BaseModel):
    id: int
    user_id: int
    user_email: Optional[str] = None
    user_display_name: Optional[str] = None
    provider: str
    coins: float
    amount_mmk: int
    sender_name: str
    sender_phone: str
    transaction_id: str
    receipt_image: Optional[str] = None
    note: Optional[str] = None
    status: str
    admin_note: Optional[str] = None
    reviewed_by: Optional[int] = None
    reviewed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class PaymentReviewAction(BaseModel):
    admin_note: Optional[str] = Field(default=None, max_length=255)
