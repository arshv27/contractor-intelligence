"""
Pydantic models for data validation and SQLAlchemy models for persistence.

This module defines the data structures used throughout the application.
"""

from datetime import datetime
from typing import Optional, Any
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Column, Integer, String, Text, DateTime, JSON, Float
from sqlalchemy.orm import declarative_base

# SQLAlchemy Base
Base = declarative_base()


# =============================================================================
# Pydantic Models (Data Transfer / Validation)
# =============================================================================

class ContractorBase(BaseModel):
    """
    Base Pydantic model for contractor data validation.
    
    Attributes:
        gaf_id: Unique identifier from GAF (if available).
        company_name: Name of the contractor business.
        phone: Contact phone number.
        address: Full street address.
        city: City name.
        state: State abbreviation.
        zip_code: Postal code.
        website: Company website URL.
        certification_level: GAF certification tier.
        rating: Customer rating (if available).
        latitude: Geographic latitude.
        longitude: Geographic longitude.
    """
    gaf_id: Optional[str] = None
    company_name: str
    phone: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    website: Optional[str] = None
    certification_level: Optional[str] = None
    rating: Optional[float] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    raw_data: dict = Field(default_factory=dict)
    
    @field_validator('phone', mode='before')
    @classmethod
    def clean_phone(cls, v: Any) -> Optional[str]:
        """Remove non-numeric characters from phone for consistency."""
        if v is None:
            return None
        # Keep digits and common separators
        return str(v).strip() if v else None

    class Config:
        from_attributes = True


class ContractorCreate(ContractorBase):
    """Model for creating a new contractor record."""
    source_zip_code: str  # The zip code used to find this contractor


class ContractorResponse(ContractorBase):
    """Model for API responses with database fields."""
    id: int
    source_zip_code: str
    created_at: datetime
    updated_at: datetime


class ScrapeResult(BaseModel):
    """
    Result of a single scrape operation.
    
    Attributes:
        zip_code: The zip code that was scraped.
        contractors_found: Number of contractors discovered.
        contractors_saved: Number of contractors saved to DB (new or updated).
        errors: List of error messages encountered.
        duration_seconds: Time taken for the scrape.
    """
    zip_code: str
    contractors_found: int = 0
    contractors_saved: int = 0
    errors: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0


# =============================================================================
# SQLAlchemy ORM Models (Database Tables)
# =============================================================================

class ContractorDB(Base):
    """
    SQLAlchemy model for the contractors table.
    
    Uses hybrid storage: structured columns for querying + JSONB for raw data.
    """
    __tablename__ = "contractors"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    gaf_id = Column(String(255), unique=True, nullable=True, index=True)
    company_name = Column(String(255), nullable=False, index=True)
    phone = Column(String(50), nullable=True)
    address = Column(Text, nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(50), nullable=True)
    zip_code = Column(String(20), nullable=True, index=True)
    website = Column(String(255), nullable=True)
    certification_level = Column(String(100), nullable=True)
    rating = Column(Float, nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    source_zip_code = Column(String(20), nullable=False, index=True)
    
    # Store full raw API response for future-proofing
    raw_data = Column(JSON, nullable=True)
    
    # Enrichment fields for agentic data processing
    enrichment_status = Column(String(20), default='PENDING', nullable=False)  # PENDING, PROCESSING, COMPLETED, FAILED, NO_RESULTS
    enrichment_attempts = Column(Integer, default=0, nullable=False)
    enrichment_data = Column(JSON, default=dict, nullable=True)  # Stores AI findings
    enrichment_notes = Column(Text, nullable=True)  # Error messages or notes
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    @property
    def tier_level(self) -> int:
        """
        Returns numeric tier level for sorting (higher = prioritize first).
        GAF Master Elite = 2, GAF Certified = 1, Others = 0
        """
        if self.certification_level:
            cert_lower = self.certification_level.lower()
            if 'master elite' in cert_lower:
                return 2
            elif 'certified' in cert_lower:
                return 1
        return 0
    
    def __repr__(self) -> str:
        return f"<Contractor(id={self.id}, name='{self.company_name}', zip='{self.zip_code}')>"


class InsightDB(Base):
    """
    SQLAlchemy model for AI-generated insights.
    
    Stores summaries, talking points, and other AI-generated content.
    """
    __tablename__ = "insights"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    contractor_id = Column(Integer, nullable=False, index=True)
    insight_type = Column(String(50), nullable=False)  # 'summary', 'talking_points', etc.
    content = Column(Text, nullable=False)
    model_version = Column(String(50), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    def __repr__(self) -> str:
        return f"<Insight(id={self.id}, type='{self.insight_type}', contractor_id={self.contractor_id})>"
