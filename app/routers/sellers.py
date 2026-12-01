from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_read_db, get_write_db
from app.models import Seller
from app.schemas import SellerCreate, SellerRead, SellerUpdate

router = APIRouter(prefix="/sellers", tags=["sellers"])

@router.post("", response_model=SellerRead, status_code=status.HTTP_201_CREATED)
async def create_seller(payload: SellerCreate, db: AsyncSession = Depends(get_write_db)):
    seller = Seller(**payload.model_dump())
    db.add(seller)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A seller with this email already exists")

    await db.refresh(seller)
    return seller


@router.patch("/{seller_id}", response_model=SellerRead)
async def update_seller(
    seller_id: int, payload: SellerUpdate, db: AsyncSession = Depends(get_write_db)
):
    seller = await db.get(Seller, seller_id)
    if seller is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Seller not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(seller, field, value)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A seller with this email already exists")
    await db.refresh(seller)
    return seller


@router.delete("/{seller_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_seller(seller_id: int, db: AsyncSession = Depends(get_write_db)):
    seller = await db.get(Seller, seller_id)
    if seller is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Seller not found")
    await db.delete(seller)  # DB cascades to the seller's products
    await db.commit()


# ---------------- READS: round robin ----------------

@router.get("", response_model=list[SellerRead])
async def list_sellers(
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_read_db),
):
    result = await db.scalars(select(Seller).order_by(Seller.id).offset(skip).limit(limit))
    return result.all()


@router.get("/{seller_id}", response_model=SellerRead)
async def get_seller(seller_id: int, db: AsyncSession = Depends(get_read_db)):
    seller = await db.get(Seller, seller_id)
    if seller is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Seller not found")
    return seller
