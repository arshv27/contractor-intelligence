"""
Demo Data Seeder for GAF Contractor Database.

Generates realistic mock contractor data for demonstrating the system.
In production, this would be replaced by actual scraped data.

Usage:
    python -m src.seed_data [--count N] [--zip ZIP_CODE]
"""

import asyncio
import random
import argparse
from datetime import datetime, timedelta, timezone
from typing import List

from src.database import init_db, bulk_upsert_contractors
from src.models import ContractorCreate


# =============================================================================
# Sample Data Pools
# =============================================================================

COMPANY_PREFIXES = [
    "American", "National", "Metro", "Elite", "Premier", "Pro", "Quality",
    "Superior", "Trusted", "Expert", "Master", "Precision", "Certified",
    "United", "Liberty", "Eagle", "Star", "Royal", "Heritage", "Classic"
]

COMPANY_SUFFIXES = [
    "Roofing", "Roofing Co", "Roofing Solutions", "Roofing & Construction",
    "Roofing Services", "Roofing Contractors", "Roofing Pros", "Roof Systems",
    "Home Improvements", "Exteriors", "Construction", "Builders"
]

FIRST_NAMES = [
    "John", "Mike", "David", "Robert", "James", "William", "Thomas", "Daniel",
    "Matthew", "Anthony", "Joseph", "Christopher", "Andrew", "Brian", "Kevin"
]

LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Martinez", "Anderson", "Taylor", "Thomas", "Moore", "Jackson"
]

STREETS = [
    "Main St", "Oak Ave", "Maple Dr", "Cedar Ln", "Pine St", "Elm St",
    "Washington Ave", "Park Blvd", "Industrial Way", "Commerce Dr",
    "Business Park Rd", "Trade Center Blvd"
]

# NYC area data for 10013 (Tribeca/SoHo area)
NYC_CITIES = [
    ("New York", "NY"),
    ("Brooklyn", "NY"),
    ("Jersey City", "NJ"),
    ("Hoboken", "NJ"),
    ("Queens", "NY"),
    ("Bronx", "NY"),
    ("Newark", "NJ"),
    ("Yonkers", "NY"),
]

NYC_ZIP_CODES = [
    "10013", "10012", "10014", "10007", "10038", "10004", "10005", 
    "10006", "10280", "10281", "10282", "10001", "10002", "10003"
]

GAF_CERTIFICATIONS = [
    "GAF Certified™",
    "GAF Certified Plus™", 
    "GAF Master Elite®",
    "GAF President's Club Award",
]


# =============================================================================
# Data Generation Functions
# =============================================================================

def generate_company_name() -> str:
    """Generate a realistic roofing company name."""
    style = random.choice(["prefix_suffix", "name_roofing", "city_roofing"])
    
    if style == "prefix_suffix":
        return f"{random.choice(COMPANY_PREFIXES)} {random.choice(COMPANY_SUFFIXES)}"
    elif style == "name_roofing":
        return f"{random.choice(LAST_NAMES)}'s {random.choice(COMPANY_SUFFIXES)}"
    else:
        city = random.choice(NYC_CITIES)[0]
        return f"{city} {random.choice(COMPANY_SUFFIXES)}"


def generate_phone() -> str:
    """Generate a realistic NYC-area phone number."""
    area_codes = ["212", "718", "917", "646", "347", "929", "201", "551"]
    return f"({random.choice(area_codes)}) {random.randint(200,999)}-{random.randint(1000,9999)}"


def generate_address() -> tuple:
    """Generate address components."""
    street_num = random.randint(1, 9999)
    street = random.choice(STREETS)
    city, state = random.choice(NYC_CITIES)
    zip_code = random.choice(NYC_ZIP_CODES)
    
    return f"{street_num} {street}", city, state, zip_code


def generate_website(company_name: str) -> str:
    """Generate a website URL from company name."""
    slug = company_name.lower()
    slug = slug.replace("'s", "s").replace("&", "and")
    slug = "".join(c if c.isalnum() else "" for c in slug)
    return f"https://www.{slug}.com"


def generate_contractor(source_zip: str, gaf_id: int) -> ContractorCreate:
    """
    Generate a single mock contractor record.
    
    Args:
        source_zip: The source ZIP code for this search.
        gaf_id: Unique identifier for this contractor.
    
    Returns:
        ContractorCreate: Validated contractor object.
    """
    company_name = generate_company_name()
    address, city, state, zip_code = generate_address()
    
    # Certification weighted towards lower tiers (more realistic)
    cert_weights = [0.4, 0.3, 0.2, 0.1]  # Certified, Plus, Elite, President's
    certification = random.choices(GAF_CERTIFICATIONS, weights=cert_weights)[0]
    
    # Rating distribution (most contractors 3.5-5.0)
    rating = round(random.uniform(3.5, 5.0), 1)
    
    # NYC area coordinates (roughly)
    lat = round(40.7128 + random.uniform(-0.15, 0.15), 6)
    lng = round(-74.0060 + random.uniform(-0.15, 0.15), 6)
    
    return ContractorCreate(
        gaf_id=f"GAF-{gaf_id:06d}",
        company_name=company_name,
        phone=generate_phone(),
        address=address,
        city=city,
        state=state,
        zip_code=zip_code,
        website=generate_website(company_name),
        certification_level=certification,
        rating=rating,
        latitude=lat,
        longitude=lng,
        source_zip_code=source_zip,
        raw_data={
            "generated": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "demo_seed_data",
        }
    )


async def seed_contractors(
    count: int = 25,
    source_zip: str = "10013"
) -> int:
    """
    Seed the database with mock contractor data.
    
    Args:
        count: Number of contractors to generate.
        source_zip: Source ZIP code for the search.
    
    Returns:
        int: Number of contractors saved.
    """
    print(f"Generating {count} mock contractors for ZIP {source_zip}...")
    
    # Initialize database
    await init_db()
    
    # Generate contractors
    contractors = []
    for i in range(count):
        contractor = generate_contractor(source_zip, gaf_id=10000 + i)
        contractors.append(contractor)
    
    # Save to database
    saved_count = await bulk_upsert_contractors(contractors)
    
    print(f"Successfully saved {saved_count} contractors to database.")
    return saved_count


# =============================================================================
# CLI Entry Point
# =============================================================================

async def main():
    """CLI entry point for data seeding."""
    parser = argparse.ArgumentParser(description="Seed demo contractor data")
    parser.add_argument("--count", type=int, default=25, help="Number of contractors")
    parser.add_argument("--zip", type=str, default="10013", help="Source ZIP code")
    args = parser.parse_args()
    
    await seed_contractors(count=args.count, source_zip=args.zip)


if __name__ == "__main__":
    asyncio.run(main())
