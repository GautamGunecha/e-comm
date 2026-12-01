from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_read_db, get_write_db
from app.models import Product, Seller
from app.schemas import ProductCreate, ProductRead, ProductUpdate

router = APIRouter(prefix="/products", tags=["products"])


# ---------------- WRITES: primary only ----------------

@router.post("", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(payload: ProductCreate, db: AsyncSession = Depends(get_write_db)):
    # Validate the parent on the PRIMARY. A replica might not have a just-created seller yet.
    if await db.get(Seller, payload.seller_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Seller not found")
    product = Product(**payload.model_dump())
    db.add(product)
    try:
        await db.commit()
    except IntegrityError:  # e.g. seller deleted between the check and the insert
        await db.rollback()
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Seller not found")
    await db.refresh(product)
    return product


@router.patch("/{product_id}", response_model=ProductRead)
async def update_product(
    product_id: int, payload: ProductUpdate, db: AsyncSession = Depends(get_write_db)
):
    product = await db.get(Product, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(product, field, value)
    await db.commit()
    await db.refresh(product)
    return product


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(product_id: int, db: AsyncSession = Depends(get_write_db)):
    product = await db.get(Product, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    await db.delete(product)
    await db.commit()


# ---------------- READS: round robin ----------------

@router.get("", response_model=list[ProductRead])
async def list_products(
    seller_id: int | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_read_db),
):
    stmt = select(Product).order_by(Product.id).offset(skip).limit(limit)
    if seller_id is not None:
        stmt = stmt.where(Product.seller_id == seller_id)
    result = await db.scalars(stmt)
    return result.all()


@router.get("/{product_id}", response_model=ProductRead)
async def get_product(product_id: int, db: AsyncSession = Depends(get_read_db)):
    product = await db.get(Product, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    return product
