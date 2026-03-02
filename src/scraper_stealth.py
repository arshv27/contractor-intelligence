"""
GAF Stealth Scraper - Anti-Bot Bypass Implementation.

Key tactics from GAF_STEALTH_REF.py:
1. headless=False - Mandatory to pass Akamai visual challenges
2. Cookie warm-up - Visit homepage first to get _abck cookie
3. Human behavior simulation - Random mouse movements
4. playwright-stealth - Hide automation flags

Usage:
    python -m src.scraper_stealth 10013
"""

import asyncio
import random
import json
import time
from typing import List, Optional
from datetime import datetime

from playwright.async_api import async_playwright, Page
from playwright_stealth.stealth import Stealth

from src.config import settings
from src.models import ContractorCreate, ScrapeResult
from src.database import init_db, bulk_upsert_contractors


# Configuration
DEFAULT_ZIP = "10013"
SEARCH_RADIUS = 25


async def simulate_human_behavior(page: Page) -> None:
    """
    Simulate human mouse movements to generate sensor data for Akamai.
    
    Args:
        page: Playwright Page object.
    """
    print("[HUMAN] Simulating mouse movements...")
    for _ in range(5):
        x = random.randint(100, 1200)
        y = random.randint(100, 700)
        await page.mouse.move(x, y)
        await asyncio.sleep(random.uniform(0.3, 1.0))
    
    # Random scroll
    await page.mouse.wheel(0, random.randint(100, 300))
    await asyncio.sleep(random.uniform(0.5, 1.5))


async def warm_up_cookies(page: Page) -> None:
    """
    Visit the homepage first to acquire Akamai _abck cookies.
    
    Args:
        page: Playwright Page object.
    """
    print("[COOKIES] Warming up on homepage...")
    try:
        await page.goto("https://www.gaf.com/en-us", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
        
        # Simulate some human activity on homepage
        await simulate_human_behavior(page)
        
        # Check if we got cookies
        cookies = await page.context.cookies()
        cookie_names = [c["name"] for c in cookies]
        print(f"[COOKIES] Acquired {len(cookies)} cookies: {cookie_names[:5]}...")
        
        if "_abck" in cookie_names:
            print("[COOKIES] SUCCESS: Got Akamai _abck cookie!")
        else:
            print("[COOKIES] WARNING: No _abck cookie found, may still be blocked")
            
    except Exception as e:
        print(f"[COOKIES] Error during warm-up: {e}")


def parse_contractor_data(data: dict, source_zip: str) -> List[ContractorCreate]:
    """
    Parse API response into ContractorCreate objects.
    
    Args:
        data: Raw JSON data from API.
        source_zip: The zip code used for the search.
    
    Returns:
        List of validated contractor objects.
    """
    contractors = []
    
    # Handle various possible structures
    records = []
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict):
        for key in ["results", "contractors", "dealers", "items", "data", "searchResults"]:
            if key in data and isinstance(data[key], list):
                records = data[key]
                break
    
    for record in records:
        if not isinstance(record, dict):
            continue
            
        # Extract name (required)
        name = (
            record.get("name") or
            record.get("companyName") or
            record.get("company_name") or
            record.get("businessName") or
            record.get("dealerName") or
            ""
        )
        
        if not name or len(name.strip()) < 2:
            continue
        
        # Extract other fields
        phone = record.get("phone") or record.get("phoneNumber") or record.get("telephone")
        
        address = record.get("address")
        if isinstance(address, dict):
            address = address.get("street") or address.get("line1") or ""
        
        city = record.get("city")
        if not city and isinstance(record.get("address"), dict):
            city = record["address"].get("city")
            
        state = record.get("state") or record.get("stateProvince")
        if not state and isinstance(record.get("address"), dict):
            state = record["address"].get("state")
            
        zip_code = record.get("zip") or record.get("zipCode") or record.get("postalCode")
        if not zip_code and isinstance(record.get("address"), dict):
            zip_code = record["address"].get("zip")
        
        website = record.get("website") or record.get("url") or record.get("websiteUrl")
        certification = record.get("certification") or record.get("certificationLevel") or record.get("level")
        
        rating = record.get("rating") or record.get("averageRating")
        if rating:
            try:
                rating = float(rating)
            except:
                rating = None
        
        lat = record.get("latitude") or record.get("lat")
        lng = record.get("longitude") or record.get("lng") or record.get("lon")
        
        gaf_id = record.get("id") or record.get("contractorId") or record.get("dealerId")
        if gaf_id:
            gaf_id = str(gaf_id)
        
        try:
            contractor = ContractorCreate(
                gaf_id=gaf_id,
                company_name=name.strip(),
                phone=phone,
                address=address,
                city=city,
                state=state,
                zip_code=zip_code,
                website=website,
                certification_level=certification,
                rating=rating,
                latitude=float(lat) if lat else None,
                longitude=float(lng) if lng else None,
                source_zip_code=source_zip,
                raw_data=record,
            )
            contractors.append(contractor)
        except Exception as e:
            print(f"[WARN] Could not create contractor from record: {e}")
    
    return contractors


async def scrape_dom_fallback(page: Page, source_zip: str) -> List[ContractorCreate]:
    """
    Fallback DOM scraping when API interception fails.
    
    Args:
        page: Playwright Page object.
        source_zip: The zip code used for the search.
    
    Returns:
        List of extracted contractors.
    """
    import re
    print("[DOM] Attempting DOM fallback scraping...")
    contractors = []
    
    try:
        # Wait for page to fully load
        await asyncio.sleep(3)
        
        # Scroll to load lazy content
        for _ in range(3):
            await page.mouse.wheel(0, 500)
            await asyncio.sleep(1)
        
        # Get page HTML for SSR extraction
        html = await page.content()
        
        # Check for results count
        results_match = re.search(r'of\s+(\d+)\s+results', html)
        if results_match:
            print(f"[DOM] Page shows {results_match.group(1)} total results")
        
        # GAF contractor cards - need to find the actual card containers, not nested divs
        # Each contractor card has: name link, rating stars, location, phone link, certifications
        # The cards are typically in a list/grid container
        selectors = [
            # Try to get the direct list items or article elements
            'article:has(a[href^="tel:"])',
            'li:has(a[href^="tel:"]):has(button:has-text("Request a Quote"))',
            # Specific card class patterns (GAF uses various class naming)
            '[class*="ContractorCard"]:has(a[href^="tel:"])',
            '[class*="contractor-card"]:has(a[href^="tel:"])',
            '[class*="result-item"]:has(a[href^="tel:"])',
            # More generic but direct children of results container
            '[class*="results"] > div:has(a[href^="tel:"])',
            '[class*="list"] > div:has(a[href^="tel:"])',
            # Fallback to original
            'div:has(> button:has-text("Request a Quote")):has(a[href^="tel:"])',
        ]
        
        # Method 1: Find all tel: links and extract contractor info from parent containers
        potential_contractors = []
        try:
            phone_links = await page.locator('a[href^="tel:"]').all()
            print(f"[DOM] Found {len(phone_links)} phone links on page")
            
            seen_phones = set()
            for link in phone_links[:15]:  # Max 10-15 contractors per page
                try:
                    href = await link.get_attribute('href')
                    phone = href.replace('tel:', '').strip() if href else None
                    
                    if not phone or phone in seen_phones:
                        continue
                    seen_phones.add(phone)
                    
                    # Get the parent card container (go up multiple levels)
                    card = link
                    for _ in range(6):  # Go up to 6 levels to find card
                        parent = card.locator('..')
                        if await parent.count() > 0:
                            parent_text = await parent.inner_text()
                            # Stop when we find a container with company name indicators
                            if 'Request a Quote' in parent_text and len(parent_text) < 2500:
                                card = parent
                                break
                            card = parent
                    
                    text = await card.inner_text()
                    
                    # Skip if too short or too long
                    if len(text) < 30 or len(text) > 3000:
                        continue
                    
                    # Extract company name - look for the heading
                    name = None
                    for h_sel in ['h2', 'h3', 'h4', 'strong', 'a[href*="contractor"]']:
                        try:
                            h_el = card.locator(h_sel).first
                            if await h_el.count() > 0:
                                name_text = await h_el.inner_text()
                                # Filter out non-names
                                if (name_text and 3 < len(name_text.strip()) < 100 
                                    and 'Request' not in name_text 
                                    and 'Phone' not in name_text
                                    and not name_text.startswith('(')):
                                    name = name_text.strip()
                                    break
                        except:
                            pass
                    
                    if not name:
                        # Try first line that looks like a company name
                        lines = [l.strip() for l in text.split('\n') if l.strip()]
                        for line in lines[:5]:
                            if (3 < len(line) < 80 
                                and 'Request' not in line 
                                and 'Phone' not in line
                                and not line.startswith('(')
                                and not re.match(r'^\d', line)):
                                name = line
                                break
                    
                    if not name:
                        continue
                    
                    # Extract rating and review count
                    rating = None
                    review_count = None
                    rating_match = re.search(r'(\d\.\d)\s*\((\d+)\)', text)
                    if rating_match:
                        try:
                            rating = float(rating_match.group(1))
                            review_count = int(rating_match.group(2))
                        except:
                            pass
                    
                    # Extract distance
                    distance = None
                    dist_match = re.search(r'(\d+\.?\d*)\s*mi', text, re.IGNORECASE)
                    if dist_match:
                        distance = dist_match.group(1)
                    
                    # Extract city, state
                    city, state = None, None
                    csz_match = re.search(r'([A-Za-z\s]+),\s*([A-Z]{2})\s*[-–]', text)
                    if csz_match:
                        city = csz_match.group(1).strip()
                        state = csz_match.group(2)
                    
                    # Extract certifications
                    certifications = []
                    awards = []
                    for pattern, ptype in [("President's Club Award", "award"), ("President's Club", "cert"), 
                                          ("Master Elite", "cert"), ("Certified Plus", "cert"), ("Certified", "cert")]:
                        if pattern in text:
                            if ptype == "award":
                                awards.append(f"GAF {pattern}")
                            else:
                                certifications.append(f"GAF {pattern}")
                    
                    potential_contractors.append({
                        'name': name[:255],
                        'phone': phone,
                        'city': city,
                        'state': state,
                        'zip_code': None,
                        'certification': certifications[0] if certifications else None,
                        'rating': rating,
                        'review_count': review_count,
                        'distance': distance,
                        'awards': awards,
                        'all_certifications': certifications,
                        'raw_text': text[:2000],
                    })
                except Exception as e:
                    pass
            
            if potential_contractors:
                print(f"[DOM] Extracted {len(potential_contractors)} contractors via phone links")
        except Exception as e:
            print(f"[DOM] Phone link extraction failed: {e}")
        
        # Method 2: Fall back to card selectors if phone method didn't work well
        if len(potential_contractors) < 5:
            for selector in selectors:
                try:
                    cards = await page.locator(selector).all()
                    if cards and len(cards) >= 3:  # At least 3 to filter out headers/footers
                        print(f"[DOM] Fallback selector '{selector}': {len(cards)} elements")
                        
                        for card in cards[:20]:  # Limit to first 20
                            try:
                                text = await card.inner_text()
                                
                                # Skip if too short or looks like navigation
                                if len(text) < 20 or len(text) > 2000:
                                    continue
                                if any(nav in text.lower() for nav in ['menu', 'navigation', 'footer', 'header', 'cookie']):
                                    continue
                                
                                # Check if it looks like a contractor (has phone or address patterns)
                                has_phone = bool(re.search(r'[\(]?\d{3}[\)]?[-.\s]?\d{3}[-.\s]?\d{4}', text))
                                has_certification = any(cert in text for cert in ['Certified', 'Master Elite', 'President'])
                                
                                if has_phone or has_certification:
                                    # Extract name (usually first non-empty line or heading)
                                    name = None
                                    
                                    # Try to find heading inside card
                                    for h_sel in ['h2', 'h3', 'h4', 'h5', 'strong', 'a']:
                                        try:
                                            h_el = card.locator(h_sel).first
                                            if await h_el.count() > 0:
                                                name = await h_el.inner_text()
                                                if name and len(name.strip()) > 2 and len(name.strip()) < 100:
                                                    break
                                                name = None
                                        except:
                                            pass
                                    
                                    # Fallback: first line
                                    if not name:
                                        lines = [l.strip() for l in text.split('\n') if l.strip() and len(l.strip()) > 2]
                                        if lines:
                                            name = lines[0]
                                    
                                    if name and len(name.strip()) > 2:
                                        # Extract phone
                                        phone = None
                                        try:
                                            tel_link = card.locator('a[href^="tel:"]').first
                                            if await tel_link.count() > 0:
                                                href = await tel_link.get_attribute('href')
                                                phone = href.replace('tel:', '').strip() if href else None
                                        except:
                                            pass
                                        if not phone:
                                            phone_match = re.search(r'[\(]?\d{3}[\)]?[-.\s]?\d{3}[-.\s]?\d{4}', text)
                                            phone = phone_match.group(0) if phone_match else None
                                        
                                        # Extract rating and review count
                                        rating = None
                                        review_count = None
                                        rating_match = re.search(r'(\d\.\d)\s*\((\d+)\)', text)
                                        if rating_match:
                                            try:
                                                rating = float(rating_match.group(1))
                                                review_count = int(rating_match.group(2))
                                            except:
                                                pass
                                        
                                        # Extract distance
                                        distance = None
                                        dist_match = re.search(r'(\d+\.?\d*)\s*mi', text, re.IGNORECASE)
                                        if dist_match:
                                            distance = dist_match.group(1)
                                        
                                        # Extract city, state
                                        csz_match = re.search(r'([A-Za-z\s]+),\s*([A-Z]{2})\s*[-–]', text)
                                        if not csz_match:
                                            csz_match = re.search(r'([A-Za-z\s]+),?\s*([A-Z]{2})\s*(\d{5})?', text)
                                        
                                        city = csz_match.group(1).strip() if csz_match else None
                                        state = csz_match.group(2) if csz_match else None
                                        zip_code = csz_match.group(3) if csz_match and len(csz_match.groups()) > 2 else None
                                        
                                        # Extract certifications/awards
                                        certifications = []
                                        awards = []
                                        for pattern, ptype in [("President's Club Award", "award"), ("President's Club", "cert"), 
                                                              ("Master Elite", "cert"), ("Certified Plus", "cert"), ("Certified", "cert")]:
                                            if pattern in text:
                                                if ptype == "award":
                                                    awards.append(f"GAF {pattern}")
                                                else:
                                                    certifications.append(f"GAF {pattern}")
                                        
                                        potential_contractors.append({
                                            'name': name.strip()[:255],
                                            'phone': phone,
                                            'city': city,
                                            'state': state,
                                            'zip_code': zip_code,
                                            'certification': certifications[0] if certifications else None,
                                            'rating': rating,
                                            'review_count': review_count,
                                            'distance': distance,
                                            'awards': awards,
                                            'all_certifications': certifications,
                                            'raw_text': text[:2000],
                                        })
                            except Exception as e:
                                pass
                    
                    if potential_contractors:
                        print(f"[DOM] Found {len(potential_contractors)} via fallback selector '{selector}'")
                        break  # Stop trying more selectors
                except Exception as e:
                    continue
        
        # Convert potential_contractors to ContractorCreate objects
        if potential_contractors:
            print(f"[DOM] Converting {len(potential_contractors)} potential contractors")
            for pc in potential_contractors:
                try:
                    contractor = ContractorCreate(
                        company_name=pc['name'],
                        phone=pc.get('phone'),
                        city=pc.get('city'),
                        state=pc.get('state'),
                        zip_code=pc.get('zip_code'),
                        certification_level=pc.get('certification'),
                        rating=pc.get('rating'),
                        source_zip_code=source_zip,
                        raw_data={
                            "scraped_text": pc.get('raw_text', ''),
                            "review_count": pc.get('review_count'),
                            "distance_mi": pc.get('distance'),
                            "awards": pc.get('awards', []),
                            "all_certifications": pc.get('all_certifications', []),
                        },
                    )
                    contractors.append(contractor)
                except Exception as e:
                    pass
                    
    except Exception as e:
        print(f"[DOM] Error during DOM scraping: {e}")
    
    return contractors


async def scrape_all_pages(page: Page, source_zip: str) -> List[ContractorCreate]:
    """
    Extract ALL contractors by handling pagination.
    
    Args:
        page: Playwright Page object.
        source_zip: The zip code used for the search.
    
    Returns:
        List of all extracted contractors.
    """
    import re
    all_contractors = []
    seen_names = set()  # Track unique contractors
    
    print("[PAGINATION] Starting full extraction...")
    
    # First scroll up to see the results count header
    await page.evaluate("window.scrollTo(0, 0)")
    await asyncio.sleep(1)
    
    # Get total results count - look for "Showing 1 - 10 of 69 results" or similar
    content = await page.content()
    
    # Try various regex patterns
    total_results = 0
    patterns = [
        r'of\s+(\d+)\s+results',
        r'Showing\s+\d+\s*-\s*\d+\s+of\s+(\d+)',
        r'(\d+)\s+results\s+found',
        r'(\d+)\s+contractors?\s+found',
    ]
    
    for pattern in patterns:
        match = re.search(pattern, content, re.IGNORECASE)
        if match:
            total_results = int(match.group(1))
            print(f"[PAGINATION] Found total via pattern '{pattern}': {total_results}")
            break
    
    if total_results == 0:
        # Check for visible text element with results count
        try:
            results_text = await page.locator('text=/of \\d+ results/i').first.text_content()
            match = re.search(r'of\s+(\d+)', results_text)
            if match:
                total_results = int(match.group(1))
        except:
            pass
    
    print(f"[PAGINATION] Total results available: {total_results}")
    
    # Calculate number of pages (10 results per page)
    # Default to 7 pages based on typical GAF results (~70 contractors)
    total_pages = (total_results + 9) // 10 if total_results > 0 else 7
    total_pages = min(total_pages, 10)  # Limit to 10 pages
    print(f"[PAGINATION] Pages to scrape: {total_pages}")
    
    # Extract from each page
    for page_num in range(1, total_pages + 1):
        print(f"\n[PAGE {page_num}/{total_pages}] Extracting contractors...")
        
        # Scroll to make results visible
        await page.evaluate("window.scrollTo(0, 400)")
        await asyncio.sleep(1)
        
        # Extract contractors from current page
        page_contractors = await scrape_dom_fallback(page, source_zip)
        
        new_count = 0
        for c in page_contractors:
            name_key = c.company_name.lower().strip()
            # Only filter out clearly invalid entries (UI elements, not contractor names)
            skip_keywords = [
                'refine', 'showing', 'filter', 'results', 'page', 'load more', 
                'search', 'find a', 'request a quote', 'phone number', 'request quote',
                'get matched', 'view profile', 'certifications and awards', 'take the',
                'need help', 'shingle quiz', 'fortified roof', 'gaf is strengthening'
            ]
            
            # Minimal filtering - just need a valid company name
            is_valid = (
                name_key not in seen_names 
                and len(name_key) > 3 
                and not any(skip in name_key for skip in skip_keywords)
                and not name_key.startswith('(')  # Not a phone number
                and not re.match(r'^\d{3}', name_key)  # Doesn't start with 3+ digits
                and not name_key.startswith('phone')
            )
            
            if is_valid:
                seen_names.add(name_key)
                all_contractors.append(c)
                new_count += 1
        
        print(f"[PAGE {page_num}] Found {new_count} new contractors (total: {len(all_contractors)})")
        
        # Navigate to next page if not the last page
        if page_num < total_pages:
            next_page_num = page_num + 1
            
            # Scroll down to pagination area
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight - 500)")
            await asyncio.sleep(1)
            
            # Click the page number button
            # GAF pagination uses: [class*="pagination"] with buttons containing page numbers
            try:
                # Try clicking the specific page number in pagination
                pagination_btn = page.locator(f'[class*="pagination"] button:has-text("{next_page_num}"), [class*="pagination"] a:has-text("{next_page_num}")')
                
                if await pagination_btn.count() > 0:
                    print(f"[PAGINATION] Clicking page {next_page_num}...")
                    await pagination_btn.first.click()
                    await asyncio.sleep(3)
                else:
                    # Try clicking "Next" or arrow button
                    next_btn = page.locator('[class*="pagination"] [aria-label*="next" i], [class*="pagination"] button:has-text(">")')
                    if await next_btn.count() > 0:
                        print(f"[PAGINATION] Clicking Next button...")
                        await next_btn.first.click()
                        await asyncio.sleep(3)
                    else:
                        print(f"[PAGINATION] Could not find page {next_page_num} button")
                        break
            except Exception as e:
                print(f"[PAGINATION] Error navigating to page {next_page_num}: {e}")
                break
    
    print(f"\n[PAGINATION] Final count: {len(all_contractors)} unique contractors (of {total_results} available)")
    
    return all_contractors


async def scrape_gaf_stealth(zip_code: str) -> ScrapeResult:
    """
    Main stealth scraper function with anti-bot bypass.
    
    Args:
        zip_code: ZIP code to search.
    
    Returns:
        ScrapeResult with scrape statistics.
    """
    start_time = time.time()
    result = ScrapeResult(zip_code=zip_code)
    
    print("=" * 60)
    print(f"STEALTH SCRAPE: ZIP {zip_code}")
    print("=" * 60)
    
    # Initialize stealth
    stealth = Stealth()
    
    async with async_playwright() as p:
        # 1. Launch Browser (HEADLESS=FALSE is critical!)
        print("[BROWSER] Launching in headed mode...")
        browser = await p.chromium.launch(
            headless=False,  # MUST be False for Akamai bypass
            args=[
                "--disable-blink-features=AutomationControlled",
                "--start-maximized",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ]
        )
        
        # 2. Create context with realistic fingerprint
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
            viewport={"width": 1440, "height": 900},
            locale="en-US",
            timezone_id="America/New_York",
        )
        
        page = await context.new_page()
        
        # 3. Apply stealth patches
        print("[STEALTH] Applying stealth patches...")
        await stealth.apply_stealth_async(page)
        
        try:
            # 4. Cookie warm-up (CRITICAL!)
            await warm_up_cookies(page)
            
            # 5. Navigate to search
            search_url = f"https://www.gaf.com/en-us/roofing-contractors/residential?distance={SEARCH_RADIUS}&zip={zip_code}"
            print(f"[SEARCH] Navigating to: {search_url}")
            
            contractors = []
            
            # 6. Navigate to search page
            await page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(2)
            
            # 6b. Scroll down to find results (URL should trigger search automatically)
            print("[SEARCH] Scrolling to load results...")
            
            # Scroll down to where results should be
            for i in range(5):
                await page.evaluate(f"window.scrollBy(0, 400)")
                await asyncio.sleep(0.5)
            
            # Check if results loaded
            content = await page.content()
            import re
            results_match = re.search(r'of\s+(\d+)\s+results', content, re.IGNORECASE)
            
            if results_match:
                print(f"[SEARCH] Found {results_match.group(1)} results!")
            else:
                print("[SEARCH] Results section not found, checking page state...")
            
            # Simulate human behavior
            await simulate_human_behavior(page)
            
            # Wait for results to fully render
            await asyncio.sleep(3)
            
            # 7. Extract data from DOM (GAF uses SSR)
            # Take screenshot for debugging
            await page.screenshot(path="data/stealth_screenshot.png")
            print("[DEBUG] Screenshot saved to data/stealth_screenshot.png")
            
            # Check if we're blocked
            content = await page.content()
            if "Access Denied" in content:
                print("[BLOCKED] Still blocked by Akamai!")
                result.errors.append("Blocked by Akamai")
            else:
                # Extract ALL contractors (handle pagination/lazy loading)
                contractors = await scrape_all_pages(page, zip_code)
                print(f"[TOTAL] Extracted {len(contractors)} contractors")
            
            result.contractors_found = len(contractors)
            
            # 8. Save to database
            if contractors:
                await init_db()
                saved_count = await bulk_upsert_contractors(contractors)
                result.contractors_saved = saved_count
                print(f"[DB] Saved {saved_count} contractors to database")
                
        except Exception as e:
            error_msg = f"Error during scrape: {e}"
            print(f"[ERROR] {error_msg}")
            result.errors.append(error_msg)
            await page.screenshot(path="data/error_screenshot.png")
            
        finally:
            await browser.close()
    
    result.duration_seconds = time.time() - start_time
    print(f"[DONE] Completed in {result.duration_seconds:.2f}s")
    print(f"[RESULT] Found={result.contractors_found}, Saved={result.contractors_saved}, Errors={len(result.errors)}")
    
    return result


async def main(zip_codes: Optional[List[str]] = None):
    """Main entry point."""
    if zip_codes is None:
        zip_codes = [DEFAULT_ZIP]
    
    await init_db()
    
    for zip_code in zip_codes:
        result = await scrape_gaf_stealth(zip_code)
        
        # Polite delay between requests
        if len(zip_codes) > 1:
            await asyncio.sleep(random.uniform(3, 5))


if __name__ == "__main__":
    import sys
    zip_codes = sys.argv[1:] if len(sys.argv) > 1 else None
    asyncio.run(main(zip_codes))
