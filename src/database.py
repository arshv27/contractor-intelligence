"""
Database module for async SQLite operations using SQLAlchemy 2.0.

Provides connection management, session handling, and CRUD operations.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Optional, List, AsyncGenerator
from datetime import datetime

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import select, update, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from src.config import settings
from src.models import Base, ContractorDB, ContractorCreate, InsightDB


# =============================================================================
# Database Engine & Session Factory
# =============================================================================

# Create async engine
engine = create_async_engine(
    settings.database_url,
    echo=False,  # Set to True for SQL debugging
    future=True,
)

# Session factory
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


# =============================================================================
# Database Initialization
# =============================================================================

async def init_db() -> None:
    """
    Initialize the database by creating all tables.
    
    Should be called once at application startup.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("Database initialized successfully.")


async def drop_db() -> None:
    """
    Drop all tables. Use with caution - for development/testing only.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    print("Database tables dropped.")


# =============================================================================
# Session Context Manager
# =============================================================================

@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Async context manager for database sessions.
    
    Usage:
        async with get_session() as session:
            result = await session.execute(query)
    
    Yields:
        AsyncSession: Database session that auto-commits on success, 
                      rolls back on exception.
    """
    session = async_session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


# =============================================================================
# CRUD Operations
# =============================================================================

async def upsert_contractor(contractor_data: ContractorCreate) -> ContractorDB:
    """
    Insert or update a contractor record (upsert).
    
    Uses company_name + zip_code as the unique constraint for matching.
    If gaf_id is available, uses that instead.
    
    Args:
        contractor_data: Validated contractor data to insert/update.
    
    Returns:
        ContractorDB: The created or updated contractor record.
    """
    async with get_session() as session:
        # Check if contractor exists by gaf_id or by name+zip
        existing = None
        
        if contractor_data.gaf_id:
            result = await session.execute(
                select(ContractorDB).where(ContractorDB.gaf_id == contractor_data.gaf_id)
            )
            existing = result.scalar_one_or_none()
        
        if not existing:
            # Fallback: match by company name and source zip
            result = await session.execute(
                select(ContractorDB).where(
                    ContractorDB.company_name == contractor_data.company_name,
                    ContractorDB.source_zip_code == contractor_data.source_zip_code
                )
            )
            existing = result.scalar_one_or_none()
        
        if existing:
            # Update existing record
            for field, value in contractor_data.model_dump(exclude_unset=True).items():
                if value is not None:
                    setattr(existing, field, value)
            existing.updated_at = datetime.utcnow()
            await session.flush()
            await session.refresh(existing)
            return existing
        else:
            # Create new record
            new_contractor = ContractorDB(**contractor_data.model_dump())
            session.add(new_contractor)
            await session.flush()
            await session.refresh(new_contractor)
            return new_contractor


async def bulk_upsert_contractors(contractors: List[ContractorCreate]) -> int:
    """
    Bulk insert/update contractors efficiently.
    
    Args:
        contractors: List of contractor data to upsert.
    
    Returns:
        int: Number of contractors processed.
    """
    count = 0
    for contractor_data in contractors:
        try:
            await upsert_contractor(contractor_data)
            count += 1
        except Exception as e:
            print(f"Error upserting contractor {contractor_data.company_name}: {e}")
    return count


async def get_all_contractors(
    zip_code: Optional[str] = None,
    limit: int = 1000
) -> List[ContractorDB]:
    """
    Retrieve all contractors, optionally filtered by zip code.
    
    Args:
        zip_code: Optional filter by source zip code.
        limit: Maximum number of records to return.
    
    Returns:
        List[ContractorDB]: List of contractor records.
    """
    async with get_session() as session:
        query = select(ContractorDB)
        
        if zip_code:
            query = query.where(ContractorDB.source_zip_code == zip_code)
        
        query = query.limit(limit).order_by(ContractorDB.company_name)
        
        result = await session.execute(query)
        return list(result.scalars().all())


async def get_contractor_by_id(contractor_id: int) -> Optional[ContractorDB]:
    """
    Retrieve a single contractor by ID.
    
    Args:
        contractor_id: Database ID of the contractor.
    
    Returns:
        Optional[ContractorDB]: The contractor record or None if not found.
    """
    async with get_session() as session:
        result = await session.execute(
            select(ContractorDB).where(ContractorDB.id == contractor_id)
        )
        return result.scalar_one_or_none()


async def get_contractor_count(zip_code: Optional[str] = None) -> int:
    """
    Get total count of contractors in database.
    
    Args:
        zip_code: Optional filter by source zip code.
    
    Returns:
        int: Total number of contractors.
    """
    async with get_session() as session:
        query = select(ContractorDB)
        if zip_code:
            query = query.where(ContractorDB.source_zip_code == zip_code)
        
        result = await session.execute(query)
        return len(result.scalars().all())


async def get_unique_zip_codes() -> List[str]:
    """
    Get list of all unique source zip codes in the database.
    
    Returns:
        List[str]: Unique zip codes.
    """
    async with get_session() as session:
        result = await session.execute(
            select(ContractorDB.source_zip_code).distinct()
        )
        return [row[0] for row in result.fetchall()]


# =============================================================================
# Insight Operations
# =============================================================================

async def save_insight(
    contractor_id: int,
    insight_type: str,
    content: str,
    model_version: Optional[str] = None
) -> InsightDB:
    """
    Save an AI-generated insight for a contractor.
    
    Args:
        contractor_id: ID of the contractor this insight relates to.
        insight_type: Type of insight (e.g., 'summary', 'talking_points').
        content: The generated insight content.
        model_version: Version of the AI model used.
    
    Returns:
        InsightDB: The created insight record.
    """
    async with get_session() as session:
        insight = InsightDB(
            contractor_id=contractor_id,
            insight_type=insight_type,
            content=content,
            model_version=model_version,
        )
        session.add(insight)
        await session.flush()
        await session.refresh(insight)
        return insight


async def get_insights_for_contractor(contractor_id: int) -> List[InsightDB]:
    """
    Retrieve all insights for a specific contractor.
    
    Args:
        contractor_id: ID of the contractor.
    
    Returns:
        List[InsightDB]: List of insight records.
    """
    async with get_session() as session:
        result = await session.execute(
            select(InsightDB)
            .where(InsightDB.contractor_id == contractor_id)
            .order_by(InsightDB.created_at.desc())
        )
        return list(result.scalars().all())
