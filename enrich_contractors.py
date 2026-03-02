"""
Agentic Data Enrichment Script for GAF Contractors.

Uses Perplexity API to extract Google Reviews and business intelligence:
- Google Reviews (raw text, ratings, authors)
- Owner/Principal name
- BBB Rating
- Real website URL

Implements scalable batch processing with SQLAlchemy SKIP LOCKED pattern.
"""

import asyncio
import json
import os
import re
import sys
import logging
from datetime import datetime, timezone
from typing import Optional, List, Any
from enum import Enum

from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import select, update, text, case, desc
from sqlalchemy.orm import selectinload
from openai import OpenAI
from tavily import TavilyClient

# Add project root to path for imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.models import ContractorDB, Base
from src.config import settings

# =============================================================================
# Logging Configuration
# =============================================================================

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stderr),
    ]
)
logger = logging.getLogger(__name__)


# =============================================================================
# Enums and Constants
# =============================================================================

class EnrichmentStatus(str, Enum):
    """Status values for enrichment processing."""
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    NO_RESULTS = "NO_RESULTS"


# Default batch size for processing
DEFAULT_BATCH_SIZE = 10
MAX_ENRICHMENT_ATTEMPTS = 3


# =============================================================================
# Pydantic Output Schemas
# =============================================================================

class OwnerInfo(BaseModel):
    """
    Information about the business owner/principal.
    
    Attributes:
        name: Full name of the owner, president, or principal.
        title: Their role/title (e.g., 'Owner', 'President', 'CEO').
        confidence: Confidence score (0.0-1.0) for this extraction.
    """
    name: Optional[str] = Field(None, description="Name of the owner, president, or principal")
    title: Optional[str] = Field(None, description="Role/title of the person")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence score")


class BBBInfo(BaseModel):
    """
    Better Business Bureau rating information.
    
    Attributes:
        rating: BBB letter grade (e.g., 'A+', 'A', 'B+', 'F').
        accredited: Whether the business is BBB accredited.
        years_in_business: Number of years in business per BBB.
        complaints_count: Number of complaints in past 3 years.
    """
    rating: Optional[str] = Field(None, description="BBB letter grade (e.g., A+, B-, F)")
    accredited: Optional[bool] = Field(None, description="BBB accreditation status")
    years_in_business: Optional[int] = Field(None, description="Years in business")
    complaints_count: Optional[int] = Field(None, description="Complaints in past 3 years")
    
    @field_validator('rating', mode='before')
    @classmethod
    def normalize_rating(cls, v: Any) -> Optional[str]:
        """Normalize BBB rating format."""
        if v is None:
            return None
        rating_str = str(v).strip().upper()
        # Valid BBB ratings
        valid_ratings = ['A+', 'A', 'A-', 'B+', 'B', 'B-', 'C+', 'C', 'C-', 'D+', 'D', 'D-', 'F', 'NR']
        return rating_str if rating_str in valid_ratings else None


class RawReview(BaseModel):
    """
    Individual review extracted from search results.
    
    Attributes:
        text: The review text/content.
        rating: Star rating if available (1-5).
        source: Where the review came from (google, yelp, bbb, etc.).
        author: Reviewer name if available.
        date: Review date if available.
        source_url: URL where the review was found.
    """
    text: str = Field(..., description="Review text content")
    rating: Optional[float] = Field(None, ge=1.0, le=5.0, description="Star rating")
    source: str = Field(default="unknown", description="Review source (google, yelp, bbb)")
    author: Optional[str] = Field(None, description="Reviewer name")
    date: Optional[str] = Field(None, description="Review date")
    source_url: Optional[str] = Field(None, description="URL where review was found")


class ReviewInfo(BaseModel):
    """
    Customer review aggregation information.
    
    Attributes:
        google_rating: Average Google star rating (1.0-5.0).
        google_review_count: Total number of Google reviews.
        yelp_rating: Average Yelp star rating (1.0-5.0).
        yelp_review_count: Total number of Yelp reviews.
        sentiment_summary: AI-generated 2-3 sentence sentiment summary.
        raw_reviews: List of individual reviews extracted (up to 50).
    """
    google_rating: Optional[float] = Field(None, ge=1.0, le=5.0, description="Google star rating")
    google_review_count: Optional[int] = Field(None, ge=0, description="Number of Google reviews")
    yelp_rating: Optional[float] = Field(None, ge=1.0, le=5.0, description="Yelp star rating")
    yelp_review_count: Optional[int] = Field(None, ge=0, description="Number of Yelp reviews")
    sentiment_summary: Optional[str] = Field(None, description="2-3 sentence sentiment summary")
    raw_reviews: List[RawReview] = Field(default_factory=list, description="Individual reviews (up to 50)")


class ContractorSummary(BaseModel):
    """
    Textual summary of the contractor's business profile.
    
    Attributes:
        summary: Full textual description of the contractor.
        market_focus: Residential, Commercial, or Residential and Commercial.
        service_tier: Budget, Mid-range, Premium/Luxury.
        company_size: Small, Medium, Large estimate.
        typical_project_size: Rough estimate of average project value.
        specializations: List of specific services or niches.
        years_in_business: Estimated years operating.
        service_area: Geographic coverage.
    """
    summary: Optional[str] = Field(None, description="Full textual business summary")
    market_focus: Optional[str] = Field(None, description="Residential, Commercial, or Residential and Commercial")
    service_tier: Optional[str] = Field(None, description="Budget, Mid-range, Premium/Luxury")
    company_size: Optional[str] = Field(None, description="Small (<10), Medium (10-50), Large (50+)")
    typical_project_size: Optional[str] = Field(None, description="e.g., $5K-$15K, $15K-$50K")
    specializations: List[str] = Field(default_factory=list, description="Specific services offered")
    years_in_business: Optional[int] = Field(None, description="Years operating")
    service_area: Optional[str] = Field(None, description="Geographic coverage")


class EnrichedProfile(BaseModel):
    """
    Complete enriched profile for a contractor.
    
    Combines owner info, BBB data, review aggregation, and business summary.
    All fields are Optional to handle 'Not Found' scenarios gracefully.
    
    Attributes:
        owner: Owner/principal information.
        bbb: Better Business Bureau information.
        reviews: Review aggregation data.
        contractor_summary: Detailed business profile summary.
        website: Verified business website URL.
        source_urls: URLs used as sources for this data.
        extracted_at: Timestamp when data was extracted.
    """
    model_config = {"ser_json_timedelta": "iso8601"}
    
    owner: OwnerInfo = Field(default_factory=OwnerInfo)
    bbb: BBBInfo = Field(default_factory=BBBInfo)
    reviews: ReviewInfo = Field(default_factory=ReviewInfo)
    contractor_summary: ContractorSummary = Field(default_factory=ContractorSummary)
    website: Optional[str] = Field(None, description="Verified business website URL")
    source_urls: List[str] = Field(default_factory=list, description="Source URLs for data")
    extracted_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    extraction_notes: Optional[str] = Field(None, description="Notes about extraction quality")


# =============================================================================
# Database Configuration
# =============================================================================

def get_database_url() -> str:
    """
    Get database URL from environment or settings.
    
    Supports both SQLite (dev) and PostgreSQL (production).
    For PostgreSQL SKIP LOCKED support, use asyncpg driver.
    
    Returns:
        str: Database connection URL.
    """
    db_url = os.getenv("DATABASE_URL", settings.database_url)
    
    # Convert postgres:// to postgresql+asyncpg:// for async support
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif db_url.startswith("postgresql://"):
        db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    
    return db_url


def is_postgresql(db_url: str) -> bool:
    """Check if database URL is PostgreSQL (supports SKIP LOCKED)."""
    return "postgresql" in db_url or "postgres" in db_url


# Create async engine
engine = create_async_engine(
    get_database_url(),
    echo=os.getenv("SQL_DEBUG", "false").lower() == "true",
    future=True,
)

# Session factory
async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


# =============================================================================
# Tavily Search Client
# =============================================================================

class TavilySearchTool:
    """
    Wrapper for Tavily search API with retry logic.
    
    Attributes:
        client: TavilyClient instance.
        max_retries: Maximum number of retry attempts.
    """
    
    def __init__(self, api_key: Optional[str] = None, max_retries: int = 3):
        """
        Initialize Tavily search client.
        
        Args:
            api_key: Tavily API key. Defaults to TAVILY_API_KEY from settings or env var.
            max_retries: Maximum retry attempts for failed searches.
        
        Raises:
            ValueError: If no API key is provided or found in environment.
        """
        self.api_key = api_key or settings.tavily_api_key or os.getenv("TAVILY_API_KEY")
        if not self.api_key:
            raise ValueError(
                "Tavily API key required. Set TAVILY_API_KEY in .env file "
                "or pass api_key parameter."
            )
        self.client = TavilyClient(api_key=self.api_key)
        self.max_retries = max_retries
    
    async def search(
        self,
        query: str,
        search_depth: str = "advanced",
        max_results: int = 5,
        include_domains: Optional[List[str]] = None,
    ) -> dict:
        """
        Execute a Tavily search query.
        
        Args:
            query: Search query string.
            search_depth: 'basic' or 'advanced' search depth.
            max_results: Maximum number of results to return.
            include_domains: Optional list of domains to prioritize.
        
        Returns:
            dict: Search results with 'results' key containing list of findings.
        """
        for attempt in range(self.max_retries):
            try:
                # Tavily client is synchronous, run in executor
                loop = asyncio.get_event_loop()
                result = await loop.run_in_executor(
                    None,
                    lambda: self.client.search(
                        query=query,
                        search_depth=search_depth,
                        max_results=max_results,
                        include_domains=include_domains or [],
                    )
                )
                return result
            except Exception as e:
                logger.warning(f"Search attempt {attempt + 1} failed: {e}")
                if attempt == self.max_retries - 1:
                    logger.error(f"All search attempts failed for query: {query}")
                    return {"results": [], "error": str(e)}
                await asyncio.sleep(1 * (attempt + 1))  # Exponential backoff
        
        return {"results": []}


# =============================================================================
# Perplexity Review Extractor
# =============================================================================

class PerplexityReviewExtractor:
    """
    Uses Perplexity API to extract Google reviews for businesses.
    
    Perplexity has web search built-in and can extract structured
    review information much better than basic search APIs.
    """
    
    PERPLEXITY_BASE_URL = "https://api.perplexity.ai"
    
    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize Perplexity client.
        
        Args:
            api_key: Perplexity API key. Defaults to settings or env var.
        """
        self.api_key = api_key or settings.perplexity_api_key or os.getenv("PERPLEXITY_API_KEY")
        if not self.api_key:
            raise ValueError(
                "Perplexity API key required. Set PERPLEXITY_API_KEY in .env file."
            )
        
        self.client = OpenAI(
            api_key=self.api_key,
            base_url=self.PERPLEXITY_BASE_URL,
        )
    
    async def extract_google_reviews(
        self,
        company_name: str,
        city: Optional[str] = None,
        state: Optional[str] = None,
        max_reviews: int = 30,
    ) -> List[RawReview]:
        """
        Extract customer reviews for a business using Perplexity.
        
        Searches for reviews from Google, Yelp, BBB, Thumbtack, HomeAdvisor, etc.
        
        Args:
            company_name: Name of the business.
            city: City where business is located.
            state: State where business is located.
            max_reviews: Maximum number of reviews to extract.
        
        Returns:
            List[RawReview]: Extracted reviews with text, rating, author, source.
        """
        location = f"{city}, {state}" if city and state else ""
        location_str = f" in {location}" if location else ""
        
        prompt = f"""Search for customer reviews for "{company_name}"{location_str} (roofing contractor).

Find reviews from Google Maps, Yelp, BBB, Thumbtack, HomeAdvisor, Angi, and any other review sites.

Return a JSON array with this format:
[
  {{"text": "full review text", "rating": 5, "author": "John D.", "source": "google"}},
  {{"text": "another review", "rating": 4, "author": "Jane S.", "source": "yelp"}}
]

Requirements:
- Find up to {max_reviews} actual customer reviews
- Include full review text when available (or excerpt if truncated)
- Rating: 1-5 stars (null if not available)
- Author: reviewer name (null if not visible)  
- Source: where the review is from (google, yelp, bbb, thumbtack, homeadvisor, angi, etc.)
- If no reviews found at all, return: []
- Return ONLY the JSON array, no other text"""

        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.client.chat.completions.create(
                    model="sonar",  # Perplexity's web-search model
                    messages=[
                        {
                            "role": "system",
                            "content": "You are a data extraction assistant. Extract Google reviews and return them as valid JSON only. No explanations or other text."
                        },
                        {
                            "role": "user", 
                            "content": prompt
                        }
                    ],
                    temperature=0.1,  # Low temperature for consistent extraction
                )
            )
            
            content = response.choices[0].message.content.strip()
            logger.debug(f"Perplexity response: {content[:500]}")
            
            # Parse the JSON response
            reviews = self._parse_review_response(content, company_name)
            return reviews[:max_reviews]
            
        except Exception as e:
            logger.error(f"Perplexity extraction failed for {company_name}: {e}")
            return []
    
    def _parse_review_response(self, content: str, company_name: str) -> List[RawReview]:
        """
        Parse Perplexity response into RawReview objects.
        
        Args:
            content: Raw response from Perplexity.
            company_name: Company name for logging.
        
        Returns:
            List[RawReview]: Parsed reviews.
        """
        reviews = []
        
        # Try to extract JSON from the response
        # Sometimes the model wraps JSON in markdown code blocks
        json_match = re.search(r'\[[\s\S]*\]', content)
        if not json_match:
            logger.warning(f"No JSON array found in Perplexity response for {company_name}")
            return []
        
        try:
            json_str = json_match.group(0)
            review_data = json.loads(json_str)
            
            if not isinstance(review_data, list):
                logger.warning(f"Perplexity response is not a list for {company_name}")
                return []
            
            for item in review_data:
                if not isinstance(item, dict):
                    continue
                
                text = item.get("text", "").strip()
                if not text or len(text) < 10:
                    continue
                
                # Parse rating
                rating = None
                if "rating" in item and item["rating"] is not None:
                    try:
                        rating = float(item["rating"])
                        if not (1.0 <= rating <= 5.0):
                            rating = None
                    except (ValueError, TypeError):
                        pass
                
                # Get source from response, default to google
                source = item.get("source", "google").lower()
                if source not in ["google", "yelp", "bbb", "thumbtack", "homeadvisor", "angi", "birdeye", "gaf"]:
                    source = "web"
                
                reviews.append(RawReview(
                    text=text,
                    rating=rating,
                    source=source,
                    author=item.get("author"),
                    date=item.get("date"),
                    source_url=f"https://www.google.com/search?q={company_name.replace(' ', '+')}+reviews",
                ))
            
            logger.info(f"Parsed {len(reviews)} Google reviews for {company_name}")
            return reviews
            
        except json.JSONDecodeError as e:
            logger.warning(f"Failed to parse JSON from Perplexity for {company_name}: {e}")
            return []
    
    async def extract_business_info(
        self,
        company_name: str,
        city: Optional[str] = None,
        state: Optional[str] = None,
    ) -> dict:
        """
        Extract business information (owner, BBB rating, website).
        
        Args:
            company_name: Name of the business.
            city: City location.
            state: State location.
        
        Returns:
            dict: Business information.
        """
        location = f"{city}, {state}" if city and state else ""
        location_str = f" in {location}" if location else ""
        
        prompt = f"""Find business information for "{company_name}"{location_str} (roofing contractor).

Return ONLY a JSON object with this exact format (no other text):
{{
  "owner_name": "name or null",
  "owner_title": "title or null", 
  "bbb_rating": "A+ or A or B+ etc or null",
  "bbb_accredited": true/false/null,
  "google_rating": 4.5,
  "google_review_count": 123,
  "website": "https://example.com or null"
}}

Return ONLY valid JSON, no explanations."""

        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.client.chat.completions.create(
                    model="sonar",
                    messages=[
                        {
                            "role": "system",
                            "content": "You are a data extraction assistant. Return only valid JSON."
                        },
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ],
                    temperature=0.1,
                )
            )
            
            content = response.choices[0].message.content.strip()
            
            # Extract JSON object
            json_match = re.search(r'\{[\s\S]*\}', content)
            if json_match:
                return json.loads(json_match.group(0))
            
            return {}
            
        except Exception as e:
            logger.error(f"Perplexity business info extraction failed: {e}")
            return {}
    
    async def extract_contractor_summary(
        self,
        company_name: str,
        city: Optional[str] = None,
        state: Optional[str] = None,
    ) -> ContractorSummary:
        """
        Extract a detailed business summary for a contractor.
        
        Gathers information about market focus, company size, specializations,
        and typical project scope.
        
        Args:
            company_name: Name of the business.
            city: City location.
            state: State location.
        
        Returns:
            ContractorSummary: Detailed business profile.
        """
        location = f"{city}, {state}" if city and state else ""
        location_str = f" in {location}" if location else ""
        
        prompt = f"""Research "{company_name}"{location_str} (roofing contractor) and provide a business profile.

Return a JSON object with this format:
{{
  "summary": "2-4 sentence description of the company, what they do, their reputation, and any notable characteristics",
  "market_focus": "Residential, Commercial, or Residential and Commercial",
  "service_tier": "Budget, Mid-range, or Premium/Luxury (based on their positioning and reviews)",
  "company_size": "Small (under 10 employees), Medium (10-50), or Large (50+)",
  "typical_project_size": "Estimated range like '$5K-$15K' or '$20K-$50K' or 'Varies widely'",
  "specializations": ["list", "of", "specific", "services"],
  "years_in_business": number or null,
  "service_area": "Geographic coverage description"
}}

For specializations, include things like:
- Roof types: shingle, metal, flat, tile, slate, TPO, EPDM
- Services: repairs, replacements, new construction, storm damage, inspections
- Related: gutters, siding, skylights, solar

Base your assessment on available online information. If data is unavailable, use null.
Return ONLY valid JSON."""

        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: self.client.chat.completions.create(
                    model="sonar",
                    messages=[
                        {
                            "role": "system",
                            "content": "You are a business research assistant. Extract company profiles and return as JSON."
                        },
                        {
                            "role": "user",
                            "content": prompt
                        }
                    ],
                    temperature=0.2,
                )
            )
            
            content = response.choices[0].message.content.strip()
            logger.debug(f"Contractor summary response: {content[:500]}")
            
            # Extract JSON object
            json_match = re.search(r'\{[\s\S]*\}', content)
            if json_match:
                data = json.loads(json_match.group(0))
                
                # Parse into ContractorSummary
                return ContractorSummary(
                    summary=data.get("summary"),
                    market_focus=data.get("market_focus"),
                    service_tier=data.get("service_tier"),
                    company_size=data.get("company_size"),
                    typical_project_size=data.get("typical_project_size"),
                    specializations=data.get("specializations", []),
                    years_in_business=data.get("years_in_business"),
                    service_area=data.get("service_area"),
                )
            
            return ContractorSummary()
            
        except Exception as e:
            logger.error(f"Perplexity contractor summary extraction failed: {e}")
            return ContractorSummary()


# =============================================================================
# Data Extraction Logic
# =============================================================================

MAX_RAW_REVIEWS = 50  # Maximum number of raw reviews to store


def extract_raw_reviews_from_content(
    content: str,
    source: str,
    source_url: str,
) -> List[RawReview]:
    """
    Extract individual review snippets from search result content.
    
    Uses heuristics to identify review-like text patterns.
    
    Args:
        content: Text content from search result.
        source: Source platform (google, yelp, bbb, etc.).
        source_url: URL where the content was found.
    
    Returns:
        List[RawReview]: Extracted review objects.
    """
    reviews = []
    
    # Words that indicate this is NOT a review (navigation, legal, etc.)
    noise_indicators = [
        'cookie', 'cookies', 'privacy policy', 'terms of service', 'sign in',
        'log in', 'sign up', 'subscribe', 'newsletter', 'advertising',
        'javascript', 'browser', 'enable', 'disable', 'settings',
        'back to search', 'add photo', 'location & hours', 'do you recommend',
        'verify this business', 'read full review', 'personalise your experience',
    ]
    
    def is_noise(text: str) -> bool:
        """Check if text is likely noise (not a real review)."""
        text_lower = text.lower()
        # Check for noise indicators
        if any(indicator in text_lower for indicator in noise_indicators):
            return True
        # Too short to be meaningful
        if len(text.strip()) < 30:
            return True
        # Mostly non-alphabetic (likely markup/code)
        alpha_ratio = sum(c.isalpha() for c in text) / max(len(text), 1)
        if alpha_ratio < 0.5:
            return True
        return False
    
    # Review-positive keywords (indicate actual review content)
    review_keywords = [
        'hired', 'worked with', 'recommend', 'experience', 'service',
        'roof', 'roofing', 'job', 'work', 'project', 'installation',
        'professional', 'quality', 'price', 'cost', 'team', 'crew',
        'excellent', 'great', 'good', 'terrible', 'bad', 'poor',
        'satisfied', 'happy', 'disappointed', 'contractor', 'company'
    ]
    
    def looks_like_review(text: str) -> bool:
        """Check if text looks like actual review content."""
        text_lower = text.lower()
        # Must contain at least one review keyword
        keyword_count = sum(1 for kw in review_keywords if kw in text_lower)
        return keyword_count >= 1
    
    # Pattern 1: Quoted text (reviews are often in quotes)
    quote_pattern = r'"([^"]{30,500})"'
    quotes = re.findall(quote_pattern, content)
    for quote in quotes:
        if not is_noise(quote) and looks_like_review(quote):
            reviews.append(RawReview(
                text=quote.strip(),
                source=source,
                source_url=source_url,
            ))
    
    # Pattern 2: Star rating followed by text
    star_review_pattern = r'(\d(?:\.\d)?)\s*(?:stars?|/5)[:\s]*["\']?([^"\']{30,400})["\']?'
    star_reviews = re.findall(star_review_pattern, content, re.IGNORECASE)
    for rating, text in star_reviews:
        try:
            rating_float = float(rating)
            if 1.0 <= rating_float <= 5.0 and not is_noise(text):
                # Star-rated text is more likely to be a review
                reviews.append(RawReview(
                    text=text.strip(),
                    rating=rating_float,
                    source=source,
                    source_url=source_url,
                ))
        except ValueError:
            pass
    
    # Pattern 3: Review-like sentences (starts with "I", contains service keywords)
    sentences = re.split(r'[.!?]+', content)
    for sentence in sentences:
        sentence = sentence.strip()
        if len(sentence) > 40 and len(sentence) < 500:
            if is_noise(sentence):
                continue
            # Check if it looks like a review
            review_starters = ('i ', 'we ', 'they ', 'the team', 'this company', 'these guys', 'the crew')
            starts_like_review = sentence.lower().startswith(review_starters)
            has_review_keywords = looks_like_review(sentence)
            
            if starts_like_review and has_review_keywords:
                # Avoid duplicates
                if not any(r.text.lower()[:50] == sentence.lower()[:50] for r in reviews):
                    reviews.append(RawReview(
                        text=sentence,
                        source=source,
                        source_url=source_url,
                    ))
    
    return reviews


def extract_profile_from_search_results(
    search_results: dict,
    contractor_name: str,
    review_search_results: Optional[dict] = None,
) -> EnrichedProfile:
    """
    Extract structured profile data from Tavily search results.
    
    Uses heuristic parsing to find owner names, BBB ratings, and reviews.
    In production, this could be enhanced with an LLM for better extraction.
    
    Args:
        search_results: Tavily search response (general search).
        contractor_name: Name of the contractor for context.
        review_search_results: Optional dedicated review search results.
    
    Returns:
        EnrichedProfile: Extracted and structured profile data.
    """
    profile = EnrichedProfile()
    results = search_results.get("results", [])
    
    # Combine with review-specific results if available
    if review_search_results:
        results.extend(review_search_results.get("results", []))
    
    if not results:
        profile.extraction_notes = "No search results returned"
        return profile
    
    # Collect source URLs (deduplicated)
    profile.source_urls = list(set(r.get("url", "") for r in results if r.get("url")))
    
    # Combine all content for analysis
    all_content = " ".join([
        f"{r.get('title', '')} {r.get('content', '')}" 
        for r in results
    ]).lower()
    
    # --- Extract Owner Information ---
    owner_keywords = ['owner', 'president', 'ceo', 'founder', 'principal', 'proprietor']
    for result in results:
        content = result.get("content", "").lower()
        title = result.get("title", "").lower()
        
        # Look for BBB pages (often have owner info)
        if "bbb.org" in result.get("url", ""):
            # BBB often lists business contacts
            profile.owner.confidence = 0.7
        
        # Check for owner mentions
        for keyword in owner_keywords:
            if keyword in content or keyword in title:
                profile.owner.confidence = max(profile.owner.confidence, 0.5)
                # Note: Full name extraction would require NER/LLM
                break
    
    # --- Extract BBB Information ---
    for result in results:
        url = result.get("url", "").lower()
        content = result.get("content", "").lower()
        
        if "bbb.org" in url:
            # Extract rating from content
            for grade in ['a+', 'a-', 'a', 'b+', 'b-', 'b', 'c+', 'c-', 'c', 'd+', 'd-', 'd', 'f']:
                if f"rating: {grade}" in content or f"rating {grade}" in content or f"bbb rating: {grade}" in content:
                    profile.bbb.rating = grade.upper()
                    break
            
            # Check accreditation
            if "accredited" in content:
                profile.bbb.accredited = "not accredited" not in content
            
            break  # Only process first BBB result
    
    # --- Extract Review Information and Raw Reviews ---
    all_raw_reviews: List[RawReview] = []
    
    for result in results:
        content = result.get("content", "")
        content_lower = content.lower()
        url = result.get("url", "").lower()
        
        # Determine source
        if "google" in url:
            source = "google"
        elif "yelp" in url:
            source = "yelp"
        elif "bbb.org" in url:
            source = "bbb"
        elif "homeadvisor" in url:
            source = "homeadvisor"
        elif "angi" in url or "angieslist" in url:
            source = "angi"
        else:
            source = "web"
        
        # Extract raw reviews from this result
        raw_reviews = extract_raw_reviews_from_content(content, source, result.get("url", ""))
        all_raw_reviews.extend(raw_reviews)
        
        # Google reviews - extract rating/count
        if "google" in url or "google reviews" in content_lower:
            # Look for star patterns like "4.5 stars" or "4.5/5"
            star_pattern = r'(\d+\.?\d*)\s*(?:stars?|/5|out of 5)'
            matches = re.findall(star_pattern, content_lower)
            if matches:
                try:
                    rating = float(matches[0])
                    if 1.0 <= rating <= 5.0:
                        profile.reviews.google_rating = rating
                except ValueError:
                    pass
            
            # Look for review count
            count_pattern = r'(\d+)\s*(?:reviews?|ratings?)'
            count_matches = re.findall(count_pattern, content_lower)
            if count_matches:
                try:
                    profile.reviews.google_review_count = int(count_matches[0])
                except ValueError:
                    pass
        
        # Yelp reviews
        if "yelp" in url:
            star_pattern = r'(\d+\.?\d*)\s*(?:stars?|/5)'
            matches = re.findall(star_pattern, content_lower)
            if matches:
                try:
                    rating = float(matches[0])
                    if 1.0 <= rating <= 5.0:
                        profile.reviews.yelp_rating = rating
                except ValueError:
                    pass
    
    # Deduplicate and limit raw reviews
    seen_texts = set()
    unique_reviews = []
    for review in all_raw_reviews:
        # Normalize text for deduplication
        normalized = review.text.lower().strip()[:100]
        if normalized not in seen_texts:
            seen_texts.add(normalized)
            unique_reviews.append(review)
    
    # Store up to MAX_RAW_REVIEWS
    profile.reviews.raw_reviews = unique_reviews[:MAX_RAW_REVIEWS]
    
    # --- Extract Website ---
    for result in results:
        url = result.get("url", "")
        # Skip aggregator sites
        skip_domains = ['bbb.org', 'yelp.com', 'google.com', 'facebook.com', 
                       'yellowpages.com', 'homeadvisor.com', 'angi.com', 'gaf.com']
        
        if url and not any(domain in url.lower() for domain in skip_domains):
            # This could be the company's actual website
            if contractor_name.lower().replace(" ", "").replace(",", "")[:10] in url.lower().replace("-", "").replace("_", ""):
                profile.website = url
                break
    
    # --- Generate Sentiment Summary ---
    positive_words = ['excellent', 'great', 'professional', 'recommend', 'quality', 'reliable', 'best']
    negative_words = ['poor', 'bad', 'terrible', 'avoid', 'scam', 'unprofessional', 'late']
    
    positive_count = sum(1 for word in positive_words if word in all_content)
    negative_count = sum(1 for word in negative_words if word in all_content)
    
    if positive_count > negative_count * 2:
        profile.reviews.sentiment_summary = "Generally positive reviews. Customers highlight professionalism and quality work."
    elif negative_count > positive_count * 2:
        profile.reviews.sentiment_summary = "Mixed to negative reviews. Some customers report issues with service quality."
    elif positive_count > 0 or negative_count > 0:
        profile.reviews.sentiment_summary = "Mixed reviews with both positive and negative feedback from customers."
    
    profile.extraction_notes = f"Extracted from {len(results)} search results"
    return profile


# =============================================================================
# Worker Logic
# =============================================================================

async def fetch_pending_batch(
    session: AsyncSession,
    batch_size: int = DEFAULT_BATCH_SIZE,
    use_skip_locked: bool = True,
) -> List[ContractorDB]:
    """
    Fetch a batch of pending contractors for enrichment.
    
    Uses SKIP LOCKED pattern for PostgreSQL to allow concurrent workers.
    Falls back to simple SELECT for SQLite.
    
    Prioritizes 'GAF Master Elite' contractors (tier_level 2) first.
    
    Args:
        session: Active database session.
        batch_size: Number of records to fetch.
        use_skip_locked: Whether to use FOR UPDATE SKIP LOCKED (PostgreSQL only).
    
    Returns:
        List[ContractorDB]: Batch of contractors to process.
    """
    db_url = get_database_url()
    
    # Build priority ordering - GAF Master Elite first
    # certification_level contains tier info
    priority_order = case(
        (ContractorDB.certification_level.ilike('%master elite%'), 2),
        (ContractorDB.certification_level.ilike('%certified%'), 1),
        else_=0
    ).desc()
    
    # Base query: pending records with attempts under max
    stmt = (
        select(ContractorDB)
        .where(
            ContractorDB.enrichment_status.in_([
                EnrichmentStatus.PENDING.value,
                EnrichmentStatus.FAILED.value,  # Retry failed ones
            ]),
            ContractorDB.enrichment_attempts < MAX_ENRICHMENT_ATTEMPTS,
        )
        .order_by(priority_order, ContractorDB.id)
        .limit(batch_size)
    )
    
    # Add SKIP LOCKED for PostgreSQL (enables concurrent workers)
    if use_skip_locked and is_postgresql(db_url):
        stmt = stmt.with_for_update(skip_locked=True)
    
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def mark_batch_processing(
    session: AsyncSession,
    contractor_ids: List[int],
) -> None:
    """
    Mark contractors as PROCESSING to prevent double-processing.
    
    Args:
        session: Active database session.
        contractor_ids: IDs of contractors being processed.
    """
    if not contractor_ids:
        return
    
    stmt = (
        update(ContractorDB)
        .where(ContractorDB.id.in_(contractor_ids))
        .values(
            enrichment_status=EnrichmentStatus.PROCESSING.value,
            enrichment_attempts=ContractorDB.enrichment_attempts + 1,
            updated_at=datetime.now(timezone.utc),
        )
    )
    await session.execute(stmt)


async def enrich_single_contractor(
    contractor: ContractorDB,
    perplexity_extractor: Optional[PerplexityReviewExtractor] = None,
    search_tool: Optional[TavilySearchTool] = None,
) -> tuple[EnrichedProfile, EnrichmentStatus]:
    """
    Perform agentic extraction for a single contractor using Perplexity.
    
    Primary focus: Extract Google Reviews using Perplexity API.
    Secondary: Extract business info (owner, BBB, website).
    
    Args:
        contractor: Contractor record to enrich.
        perplexity_extractor: Perplexity client for review extraction.
        search_tool: Optional Tavily client (fallback).
    
    Returns:
        tuple: (EnrichedProfile, EnrichmentStatus) - extracted data and status.
    """
    profile = EnrichedProfile()
    
    try:
        logger.info(f"Enriching: {contractor.company_name} ({contractor.city}, {contractor.state})")
        
        # === PRIMARY: Use Perplexity to extract Google Reviews ===
        if perplexity_extractor:
            logger.info(f"Extracting Google reviews via Perplexity for {contractor.company_name}")
            
            # Extract Google reviews
            raw_reviews = await perplexity_extractor.extract_google_reviews(
                company_name=contractor.company_name,
                city=contractor.city,
                state=contractor.state,
                max_reviews=30,
            )
            
            profile.reviews.raw_reviews = raw_reviews
            
            # Calculate average rating from reviews
            if raw_reviews:
                ratings = [r.rating for r in raw_reviews if r.rating is not None]
                if ratings:
                    profile.reviews.google_rating = round(sum(ratings) / len(ratings), 1)
                profile.reviews.google_review_count = len(raw_reviews)
                
                # Generate sentiment summary from reviews
                profile.reviews.sentiment_summary = _generate_sentiment_from_reviews(raw_reviews)
            
            # Extract business info (owner, BBB, website)
            logger.info(f"Extracting business info via Perplexity for {contractor.company_name}")
            biz_info = await perplexity_extractor.extract_business_info(
                company_name=contractor.company_name,
                city=contractor.city,
                state=contractor.state,
            )
            
            if biz_info:
                # Owner info
                if biz_info.get("owner_name"):
                    profile.owner.name = biz_info["owner_name"]
                    profile.owner.title = biz_info.get("owner_title")
                    profile.owner.confidence = 0.8
                
                # BBB info
                if biz_info.get("bbb_rating"):
                    profile.bbb.rating = biz_info["bbb_rating"]
                if biz_info.get("bbb_accredited") is not None:
                    profile.bbb.accredited = biz_info["bbb_accredited"]
                
                # Google rating from business info (if not from reviews)
                if not profile.reviews.google_rating and biz_info.get("google_rating"):
                    profile.reviews.google_rating = biz_info["google_rating"]
                if not profile.reviews.google_review_count and biz_info.get("google_review_count"):
                    profile.reviews.google_review_count = biz_info["google_review_count"]
                
                # Website
                if biz_info.get("website"):
                    profile.website = biz_info["website"]
            
            num_reviews = len(profile.reviews.raw_reviews)
            profile.extraction_notes = f"Extracted {num_reviews} Google reviews via Perplexity"
            
            if num_reviews > 0 or profile.owner.name or profile.bbb.rating:
                return profile, EnrichmentStatus.COMPLETED
            else:
                profile.extraction_notes = "Perplexity found no reviews or business data"
                return profile, EnrichmentStatus.NO_RESULTS
        
        # === FALLBACK: Use Tavily if no Perplexity ===
        elif search_tool:
            logger.info(f"Falling back to Tavily for {contractor.company_name}")
            
            location = f"{contractor.city}, {contractor.state}" if contractor.city and contractor.state else ""
            query = f"{contractor.company_name} {location} roofing contractor reviews"
            
            search_results = await search_tool.search(
                query=query,
                search_depth="advanced",
                max_results=7,
            )
            
            if not search_results.get("results"):
                profile.extraction_notes = "No search results found"
                return profile, EnrichmentStatus.NO_RESULTS
            
            # Use legacy extraction
            profile = extract_profile_from_search_results(
                search_results,
                contractor.company_name,
            )
            
            return profile, EnrichmentStatus.COMPLETED
        
        else:
            profile.extraction_notes = "No extraction tool available"
            return profile, EnrichmentStatus.FAILED
        
    except Exception as e:
        logger.error(f"Error enriching contractor {contractor.id}: {e}")
        profile.extraction_notes = f"Extraction error: {str(e)}"
        return profile, EnrichmentStatus.FAILED


def _generate_sentiment_from_reviews(reviews: List[RawReview]) -> str:
    """
    Generate sentiment summary from raw reviews.
    
    Args:
        reviews: List of raw reviews.
    
    Returns:
        str: Sentiment summary.
    """
    if not reviews:
        return "No reviews available for sentiment analysis."
    
    positive_keywords = ['excellent', 'great', 'amazing', 'professional', 'recommend', 
                        'quality', 'fantastic', 'best', 'wonderful', 'outstanding']
    negative_keywords = ['poor', 'bad', 'terrible', 'awful', 'avoid', 'worst',
                        'unprofessional', 'disappointed', 'horrible', 'scam']
    
    all_text = " ".join(r.text.lower() for r in reviews)
    
    positive_count = sum(1 for kw in positive_keywords if kw in all_text)
    negative_count = sum(1 for kw in negative_keywords if kw in all_text)
    
    # Also consider ratings
    ratings = [r.rating for r in reviews if r.rating is not None]
    avg_rating = sum(ratings) / len(ratings) if ratings else None
    
    if avg_rating and avg_rating >= 4.5:
        return f"Highly positive reviews with {avg_rating:.1f}/5 average rating. Customers praise quality and professionalism."
    elif avg_rating and avg_rating >= 4.0:
        return f"Positive reviews with {avg_rating:.1f}/5 average rating. Most customers are satisfied with the service."
    elif avg_rating and avg_rating >= 3.0:
        return f"Mixed reviews with {avg_rating:.1f}/5 average rating. Some positive, some negative experiences reported."
    elif avg_rating:
        return f"Below average reviews with {avg_rating:.1f}/5 rating. Multiple customers report issues."
    elif positive_count > negative_count * 2:
        return "Generally positive sentiment. Customers highlight good service and quality work."
    elif negative_count > positive_count:
        return "Mixed to negative sentiment. Some customers report concerns."
    else:
        return "Mixed reviews with varying customer experiences."


async def process_batch(
    worker_id: int,
    batch_size: int = DEFAULT_BATCH_SIZE,
    perplexity_extractor: Optional[PerplexityReviewExtractor] = None,
    search_tool: Optional[TavilySearchTool] = None,
) -> int:
    """
    Process a batch of contractors for enrichment.
    
    Implements the SKIP LOCKED pattern for scalable concurrent processing.
    Uses Perplexity for Google review extraction (primary).
    
    Args:
        worker_id: Identifier for this worker (for logging).
        batch_size: Number of records to process per batch.
        perplexity_extractor: Perplexity client for review extraction.
        search_tool: Optional Tavily client (fallback).
    
    Returns:
        int: Number of contractors processed.
    """
    async with async_session_factory() as session:
        async with session.begin():
            # Fetch batch with SKIP LOCKED
            batch = await fetch_pending_batch(session, batch_size)
            
            if not batch:
                logger.info(f"Worker {worker_id}: No pending contractors to process.")
                return 0
            
            contractor_ids = [c.id for c in batch]
            logger.info(
                f"Worker {worker_id}: Processing {len(batch)} contractors "
                f"(IDs: {contractor_ids})"
            )
            
            # Mark as PROCESSING immediately to prevent double-processing
            await mark_batch_processing(session, contractor_ids)
            await session.commit()
    
    # Process outside transaction (allow long-running searches)
    processed_count = 0
    
    for contractor in batch:
        async with async_session_factory() as session:
            try:
                # Perform enrichment using Perplexity (primary) or Tavily (fallback)
                profile, status = await enrich_single_contractor(
                    contractor, 
                    perplexity_extractor=perplexity_extractor,
                    search_tool=search_tool,
                )
                
                # Update contractor record
                stmt = (
                    update(ContractorDB)
                    .where(ContractorDB.id == contractor.id)
                    .values(
                        enrichment_status=status.value,
                        enrichment_data=profile.model_dump(mode='json'),
                        enrichment_notes=profile.extraction_notes,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
                await session.execute(stmt)
                await session.commit()
                
                processed_count += 1
                logger.info(
                    f"Worker {worker_id}: Enriched contractor {contractor.id} "
                    f"({contractor.company_name}) - Status: {status.value}"
                )
                
                # Rate limiting - be polite to search API
                await asyncio.sleep(1.0)
                
            except Exception as e:
                logger.error(f"Worker {worker_id}: Failed to save enrichment for {contractor.id}: {e}")
                # Mark as failed
                async with async_session_factory() as error_session:
                    stmt = (
                        update(ContractorDB)
                        .where(ContractorDB.id == contractor.id)
                        .values(
                            enrichment_status=EnrichmentStatus.FAILED.value,
                            enrichment_notes=f"Save error: {str(e)}",
                            updated_at=datetime.now(timezone.utc),
                        )
                    )
                    await error_session.execute(stmt)
                    await error_session.commit()
    
    logger.info(f"Worker {worker_id}: Batch complete. Processed {processed_count} contractors.")
    return processed_count


async def run_enrichment_workers(
    num_workers: int = 1,
    batch_size: int = DEFAULT_BATCH_SIZE,
    continuous: bool = False,
    use_perplexity: bool = True,
) -> None:
    """
    Run multiple enrichment workers concurrently.
    
    Args:
        num_workers: Number of concurrent workers.
        batch_size: Records per batch per worker.
        continuous: If True, run continuously until no more pending records.
        use_perplexity: If True, use Perplexity for review extraction.
    """
    logger.info(f"Starting {num_workers} enrichment worker(s)...")
    
    # Initialize extractors
    perplexity_extractor = None
    search_tool = None
    
    if use_perplexity:
        try:
            perplexity_extractor = PerplexityReviewExtractor()
            logger.info("Using Perplexity API for Google review extraction")
        except ValueError as e:
            logger.warning(f"Perplexity not available: {e}")
    
    if not perplexity_extractor:
        # Fallback to Tavily
        try:
            search_tool = TavilySearchTool()
            logger.info("Falling back to Tavily for enrichment")
        except ValueError as e:
            logger.error(f"No extraction tool available: {e}")
            return
    
    while True:
        # Launch workers concurrently
        tasks = [
            process_batch(
                worker_id=i, 
                batch_size=batch_size, 
                perplexity_extractor=perplexity_extractor,
                search_tool=search_tool,
            )
            for i in range(num_workers)
        ]
        
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        # Check results
        total_processed = 0
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                logger.error(f"Worker {i} failed with exception: {result}")
            else:
                total_processed += result
        
        if not continuous or total_processed == 0:
            logger.info("Enrichment complete or no more pending records.")
            break
        
        logger.info(f"Batch round complete. Total processed: {total_processed}. Continuing...")
        await asyncio.sleep(2)  # Brief pause between batch rounds


async def add_enrichment_columns() -> None:
    """
    Add enrichment columns to existing database if they don't exist.
    
    This is a migration helper for existing databases.
    """
    async with engine.begin() as conn:
        # Check if columns exist (SQLite-compatible approach)
        try:
            await conn.execute(text("""
                ALTER TABLE contractors 
                ADD COLUMN enrichment_status VARCHAR(20) DEFAULT 'PENDING'
            """))
            logger.info("Added enrichment_status column")
        except Exception:
            logger.info("enrichment_status column already exists")
        
        try:
            await conn.execute(text("""
                ALTER TABLE contractors 
                ADD COLUMN enrichment_attempts INTEGER DEFAULT 0
            """))
            logger.info("Added enrichment_attempts column")
        except Exception:
            logger.info("enrichment_attempts column already exists")
        
        try:
            await conn.execute(text("""
                ALTER TABLE contractors 
                ADD COLUMN enrichment_data JSON DEFAULT '{}'
            """))
            logger.info("Added enrichment_data column")
        except Exception:
            logger.info("enrichment_data column already exists")
        
        try:
            await conn.execute(text("""
                ALTER TABLE contractors 
                ADD COLUMN enrichment_notes TEXT
            """))
            logger.info("Added enrichment_notes column")
        except Exception:
            logger.info("enrichment_notes column already exists")


async def get_enrichment_stats() -> dict:
    """
    Get statistics about enrichment progress.
    
    Returns:
        dict: Counts by enrichment status.
    """
    async with async_session_factory() as session:
        result = await session.execute(
            text("""
                SELECT 
                    enrichment_status,
                    COUNT(*) as count
                FROM contractors
                GROUP BY enrichment_status
            """)
        )
        stats = {row[0] or 'PENDING': row[1] for row in result.fetchall()}
        
        # Also get certification breakdown
        result = await session.execute(
            text("""
                SELECT 
                    certification_level,
                    enrichment_status,
                    COUNT(*) as count
                FROM contractors
                GROUP BY certification_level, enrichment_status
            """)
        )
        tier_stats = [
            {"tier": row[0], "status": row[1], "count": row[2]}
            for row in result.fetchall()
        ]
        
        return {
            "status_counts": stats,
            "tier_breakdown": tier_stats,
            "total": sum(stats.values()),
        }


async def add_summaries_to_completed(
    batch_size: int = 10,
) -> int:
    """
    Add contractor summaries to COMPLETED records that don't have one.
    
    This function only runs the summary extraction API call, preserving
    all existing enrichment data (reviews, owner, BBB, etc.).
    
    Args:
        batch_size: Number of records to process per batch.
    
    Returns:
        int: Number of contractors updated.
    """
    logger.info("Adding contractor summaries to COMPLETED records...")
    
    # Initialize Perplexity extractor
    try:
        perplexity = PerplexityReviewExtractor()
    except ValueError as e:
        logger.error(f"Cannot initialize Perplexity: {e}")
        return 0
    
    updated_count = 0
    
    while True:
        # Fetch COMPLETED contractors without a summary
        async with async_session_factory() as session:
            result = await session.execute(
                text("""
                    SELECT id, company_name, city, state, enrichment_data
                    FROM contractors 
                    WHERE enrichment_status = 'COMPLETED'
                    AND (
                        json_extract(enrichment_data, '$.contractor_summary.summary') IS NULL
                        OR json_extract(enrichment_data, '$.contractor_summary.summary') = ''
                        OR json_extract(enrichment_data, '$.contractor_summary') IS NULL
                    )
                    LIMIT :batch_size
                """),
                {"batch_size": batch_size}
            )
            rows = result.fetchall()
        
        if not rows:
            logger.info("No more COMPLETED contractors need summaries.")
            break
        
        logger.info(f"Processing {len(rows)} contractors for summary extraction...")
        
        for row in rows:
            contractor_id, company_name, city, state, enrichment_data_str = row
            
            try:
                # Parse existing enrichment data
                if enrichment_data_str:
                    if isinstance(enrichment_data_str, str):
                        existing_data = json.loads(enrichment_data_str)
                    else:
                        existing_data = enrichment_data_str
                else:
                    existing_data = {}
                
                logger.info(f"Extracting summary for: {company_name}")
                
                # Extract contractor summary via Perplexity
                summary = await perplexity.extract_contractor_summary(
                    company_name=company_name,
                    city=city,
                    state=state,
                )
                
                # Merge summary into existing data
                existing_data["contractor_summary"] = summary.model_dump()
                
                # Update the database
                async with async_session_factory() as session:
                    await session.execute(
                        text("""
                            UPDATE contractors 
                            SET enrichment_data = :data,
                                updated_at = :updated_at
                            WHERE id = :id
                        """),
                        {
                            "data": json.dumps(existing_data),
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                            "id": contractor_id,
                        }
                    )
                    await session.commit()
                
                updated_count += 1
                logger.info(f"Added summary for {company_name}: {summary.market_focus}, {summary.service_tier}")
                
                # Rate limiting
                await asyncio.sleep(1.0)
                
            except Exception as e:
                logger.error(f"Failed to add summary for contractor {contractor_id}: {e}")
                continue
        
        logger.info(f"Batch complete. Total updated: {updated_count}")
    
    logger.info(f"Summary addition complete. Total updated: {updated_count}")
    return updated_count


# =============================================================================
# CLI Entry Point
# =============================================================================

async def main():
    """Main entry point for the enrichment script."""
    import argparse
    
    parser = argparse.ArgumentParser(
        description="Enrich contractor records with web-sourced business intelligence"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of concurrent workers (default: 1)"
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Records per batch per worker (default: {DEFAULT_BATCH_SIZE})"
    )
    parser.add_argument(
        "--continuous",
        action="store_true",
        help="Run continuously until all records are processed"
    )
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Add enrichment columns to existing database"
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="Show enrichment statistics and exit"
    )
    parser.add_argument(
        "--add-summaries",
        action="store_true",
        help="Add contractor summaries to COMPLETED records (only runs summary API, preserves existing data)"
    )
    
    args = parser.parse_args()
    
    if args.migrate:
        logger.info("Running database migration...")
        await add_enrichment_columns()
        logger.info("Migration complete.")
        return
    
    if args.stats:
        stats = await get_enrichment_stats()
        print("\n=== Enrichment Statistics ===")
        print(f"Total contractors: {stats['total']}")
        print("\nBy Status:")
        for status, count in stats['status_counts'].items():
            print(f"  {status}: {count}")
        print("\nBy Tier & Status:")
        for item in stats['tier_breakdown']:
            print(f"  {item['tier'] or 'Unknown'} / {item['status'] or 'PENDING'}: {item['count']}")
        return
    
    if args.add_summaries:
        logger.info("Adding contractor summaries to COMPLETED records...")
        updated = await add_summaries_to_completed(batch_size=args.batch_size)
        logger.info(f"Done! Added summaries to {updated} contractors.")
        return
    
    # Check for API keys - prefer Perplexity for Google reviews
    has_perplexity = settings.perplexity_api_key or os.getenv("PERPLEXITY_API_KEY")
    has_tavily = settings.tavily_api_key or os.getenv("TAVILY_API_KEY")
    
    if has_perplexity:
        logger.info("Using Perplexity API for Google review extraction")
    elif has_tavily:
        logger.info("Perplexity not available, falling back to Tavily")
    else:
        logger.error(
            "No API key found. Please set PERPLEXITY_API_KEY (recommended) "
            "or TAVILY_API_KEY in .env file."
        )
        sys.exit(1)
    
    # Run enrichment
    await run_enrichment_workers(
        num_workers=args.workers,
        batch_size=args.batch_size,
        continuous=args.continuous,
    )


if __name__ == "__main__":
    asyncio.run(main())
