"""
AI Insights Generator - Periodic Job Script

This script can be run periodically (e.g., via cron) to generate sales insights
for contractors that have been successfully enriched but don't yet have insights.

Key Features:
- Only processes contractors where enrichment_status = 'COMPLETED'
- Skips contractors that already have insights (idempotent)
- Writes results immediately to SQLite for fast dashboard loading
- Uses enriched data (summary, market focus, service tier, company size)
"""

import os
import sys
import json
import sqlite3
import asyncio
from typing import List, Optional
from datetime import datetime
from pydantic import BaseModel, Field
from openai import AsyncOpenAI
from dotenv import load_dotenv

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config import DB_PATH

# Load environment variables
load_dotenv()

# Initialize OpenAI client
client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))


# ============================================================================
# Pydantic Models for Structured Output
# ============================================================================

class SalesInsight(BaseModel):
    """Structured sales intelligence output from the LLM."""
    buying_power_tier: str = Field(
        ..., 
        description="Tier 1 (Strategic), Tier 2 (Growth), or Tier 3 (Transactional) based on certification and rating."
    )
    strategy_angle: str = Field(
        ..., 
        description="The best sales angle: 'Premium', 'Reliability', or 'Growth'."
    )
    about_summary: str = Field(
        ...,
        description="A 2-3 sentence summary about this contractor for the sales rep to quickly understand who they're calling."
    )
    icebreaker: str = Field(
        ..., 
        description="A hyper-personalized opening sentence citing specific data points."
    )
    pitch_points: List[str] = Field(
        ..., 
        description="3 bullet points for the sales pitch."
    )
    email_draft: str = Field(
        ..., 
        description="A short, ready-to-send cold email draft."
    )


class Contractor(BaseModel):
    """Represents a contractor record from the database."""
    id: int
    company_name: str
    city: Optional[str] = None
    state: Optional[str] = None
    certification_level: Optional[str] = None
    rating: Optional[float] = None
    website: Optional[str] = None
    enrichment_data: Optional[str] = None


# ============================================================================
# Database Operations
# ============================================================================

def fetch_pending_contractors(limit: int = 50, force_all: bool = False) -> List[Contractor]:
    """
    Fetch contractors that:
    1. Have enrichment_status = 'COMPLETED' (high-quality data)
    2. Do NOT already have a SALES_STRATEGY insight (avoid duplicates) - unless force_all=True
    
    Args:
        limit: Maximum number of contractors to process in this batch.
        force_all: If True, fetch all COMPLETED contractors regardless of existing insights.
    
    Returns:
        List of Contractor objects ready for insight generation.
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    if force_all:
        cursor.execute("""
            SELECT 
                c.id, 
                c.company_name, 
                c.city, 
                c.state, 
                c.certification_level, 
                c.rating, 
                c.website, 
                c.enrichment_data
            FROM contractors c
            WHERE c.enrichment_status = 'COMPLETED'
            LIMIT ?
        """, (limit,))
    else:
        cursor.execute("""
            SELECT 
                c.id, 
                c.company_name, 
                c.city, 
                c.state, 
                c.certification_level, 
                c.rating, 
                c.website, 
                c.enrichment_data
            FROM contractors c
            WHERE c.enrichment_status = 'COMPLETED'
              AND c.id NOT IN (
                  SELECT contractor_id 
                  FROM insights 
                  WHERE insight_type = 'SALES_STRATEGY'
              )
            LIMIT ?
        """, (limit,))
    
    rows = cursor.fetchall()
    contractors = []
    for row in rows:
        contractors.append(Contractor(
            id=row['id'],
            company_name=row['company_name'],
            city=row['city'],
            state=row['state'],
            certification_level=row['certification_level'],
            rating=row['rating'],
            website=row['website'],
            enrichment_data=row['enrichment_data']
        ))
    
    conn.close()
    return contractors


def clear_all_insights():
    """Clear all existing SALES_STRATEGY insights for regeneration."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM insights WHERE insight_type = 'SALES_STRATEGY'")
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    print(f"[INFO] Cleared {deleted} existing insights.")
    return deleted


def save_insight(contractor_id: int, insight: SalesInsight) -> None:
    """
    Persist the generated insight to the database.
    
    Args:
        contractor_id: The ID of the contractor.
        insight: The structured SalesInsight object.
    """
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        INSERT INTO insights (contractor_id, insight_type, content, model_version, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (
        contractor_id, 
        'SALES_STRATEGY', 
        insight.model_dump_json(), 
        'gpt-4o', 
        datetime.now().isoformat()
    ))
    
    conn.commit()
    conn.close()
    print(f"  [DB] Saved insight for contractor ID {contractor_id}")


# ============================================================================
# LLM Insight Generation
# ============================================================================

SYSTEM_PROMPT = """You are a senior sales strategist for a major roofing supply distributor. 
Your goal is to analyze contractor data and provide actionable intelligence for sales reps.

TIER LOGIC:
- Tier 1 (Strategic): Master Elite status OR High Rating (>4.5) with High Volume OR Premium/Luxury service tier. High Revenue Potential.
- Tier 2 (Growth): Certified status OR Good Rating but low volume OR Mid-Market service tier. Upsell Potential.
- Tier 3 (Transactional): No status, low/no web presence, Budget tier. Quick Sale Potential.

ANGLE LOGIC:
- Premium: For high-rated/certified pros with premium service tier. Focus on exclusivity, warranties, brand.
- Reliability: For mid-rated pros or those with high volume. Focus on logistics, on-time delivery.
- Growth: For uncertified/newer/smaller pros. Focus on training, marketing support.

ABOUT SUMMARY: Write a concise 2-3 sentence summary that helps the sales rep quickly understand:
- What type of company this is (size, focus, specialization)
- Why they might be a good customer

IMPORTANT: Output valid JSON with these exact fields:
{
  "buying_power_tier": "Tier 1 (Strategic)" | "Tier 2 (Growth)" | "Tier 3 (Transactional)",
  "strategy_angle": "Premium" | "Reliability" | "Growth",
  "about_summary": "string - 2-3 sentence summary for sales rep",
  "icebreaker": "string - personalized opening sentence",
  "pitch_points": ["point 1", "point 2", "point 3"],
  "email_draft": "string - short email"
}
"""


def parse_enrichment_data(enrichment_json: str) -> dict:
    """Parse enrichment data and extract key fields."""
    try:
        data = json.loads(enrichment_json) if enrichment_json else {}
    except:
        data = {}
    
    summary = data.get('contractor_summary', {})
    reviews = data.get('reviews', {})
    
    return {
        'summary': summary.get('summary', ''),
        'market_focus': summary.get('market_focus', 'Unknown'),
        'service_tier': summary.get('service_tier', 'Unknown'),
        'company_size': summary.get('company_size', 'Unknown'),
        'typical_project_size': summary.get('typical_project_size', 'Unknown'),
        'specializations': summary.get('specializations', []),
        'years_in_business': summary.get('years_in_business', 'Unknown'),
        'service_area': summary.get('service_area', 'Unknown'),
        'google_rating': reviews.get('google_rating', 'N/A'),
        'google_review_count': reviews.get('google_review_count', 'N/A'),
        'sentiment': reviews.get('sentiment_summary', ''),
    }


async def generate_insight(contractor: Contractor) -> Optional[SalesInsight]:
    """
    Call OpenAI API to generate sales insights for a contractor.
    """
    # Parse enrichment data for better context
    enriched = parse_enrichment_data(contractor.enrichment_data)
    
    user_prompt = f"""Analyze this roofing contractor and provide sales intelligence:

**COMPANY INFO**
- Name: {contractor.company_name}
- Location: {contractor.city}, {contractor.state}
- GAF Certification: {contractor.certification_level or 'None'}
- Customer Rating: {contractor.rating or 'N/A'}/5.0
- Website: {contractor.website or 'N/A'}

**ENRICHED INTELLIGENCE**
- Company Summary: {enriched['summary']}
- Market Focus: {enriched['market_focus']}
- Service Tier: {enriched['service_tier']}
- Company Size: {enriched['company_size']}
- Typical Project Size: {enriched['typical_project_size']}
- Specializations: {', '.join(enriched['specializations']) if enriched['specializations'] else 'N/A'}
- Years in Business: {enriched['years_in_business']}
- Service Area: {enriched['service_area']}

**REVIEW DATA**
- Google Rating: {enriched['google_rating']}
- Google Reviews: {enriched['google_review_count']}
- Sentiment: {enriched['sentiment']}

Generate sales intelligence with:
1. Buying Power Tier
2. Strategy Angle
3. About Summary (2-3 sentences for sales rep)
4. Icebreaker (personalized opening)
5. 3 Pitch Points
6. Email Draft"""

    try:
        response = await client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt}
            ],
            response_format={"type": "json_object"},
            temperature=0.7,
            max_tokens=1200
        )
        
        result_json = json.loads(response.choices[0].message.content)
        return SalesInsight(**result_json)

    except Exception as e:
        print(f"  [ERROR] Failed for {contractor.company_name}: {e}")
        return None


# ============================================================================
# Main Execution
# ============================================================================

async def run_batch(limit: int = 100, regenerate: bool = False) -> dict:
    """
    Main batch processing function.
    
    Args:
        limit: Maximum contractors to process.
        regenerate: If True, clear all existing insights and regenerate.
    
    Returns:
        Summary dict with counts.
    """
    print("=" * 60)
    print("AI INSIGHTS GENERATOR - Batch Run")
    print("=" * 60)
    
    if regenerate:
        clear_all_insights()
    
    contractors = fetch_pending_contractors(limit=limit, force_all=regenerate)
    
    if not contractors:
        print("[INFO] No pending contractors found. All caught up!")
        return {"processed": 0, "success": 0, "failed": 0}

    print(f"[INFO] Found {len(contractors)} contractors to process.\n")
    
    success_count = 0
    fail_count = 0
    
    for i, contractor in enumerate(contractors, 1):
        print(f"[{i}/{len(contractors)}] Processing: {contractor.company_name}")
        insight = await generate_insight(contractor)
        
        if insight:
            save_insight(contractor.id, insight)
            success_count += 1
        else:
            fail_count += 1
    
    print("\n" + "=" * 60)
    print(f"BATCH COMPLETE: {success_count} success, {fail_count} failed")
    print("=" * 60)
    
    return {"processed": len(contractors), "success": success_count, "failed": fail_count}


async def main():
    """Entry point for CLI execution."""
    import sys
    regenerate = "--regenerate" in sys.argv or "-r" in sys.argv
    if regenerate:
        print("[MODE] Regenerating all insights...")
    await run_batch(limit=100, regenerate=regenerate)


if __name__ == "__main__":
    asyncio.run(main())
