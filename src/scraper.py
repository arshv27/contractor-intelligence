"""
GAF Contractor Scraper using Playwright.

This module implements a robust, async web scraper that:
1. Uses Playwright for JavaScript rendering
2. Intercepts network requests to capture clean JSON data (Plan A)
3. Extracts SSR-embedded JSON from script tags and data attributes (Plan B)
4. Falls back to DOM scraping if all else fails (Plan C)
5. Supports multiple zip codes with rate limiting
"""

import asyncio
import json
import random
import re
import time
from typing import List, Optional, Any, Dict
from datetime import datetime

from playwright.async_api import async_playwright, Page, Response, Browser
from pydantic import ValidationError

from src.config import settings
from src.models import ContractorCreate, ScrapeResult
from src.database import init_db, bulk_upsert_contractors


# =============================================================================
# SSR Data Extraction Patterns
# =============================================================================

# Common patterns for embedded JSON state in SSR applications
SSR_SCRIPT_PATTERNS = [
    # React/Next.js patterns
    r'window\.__INITIAL_STATE__\s*=\s*(\{.+?\});',
    r'window\.__PRELOADED_STATE__\s*=\s*(\{.+?\});',
    r'window\.__NEXT_DATA__\s*=\s*(\{.+?\});',
    r'window\.__NUXT__\s*=\s*(\{.+?\});',
    # Generic patterns
    r'window\.initialData\s*=\s*(\{.+?\});',
    r'window\.pageData\s*=\s*(\{.+?\});',
    r'window\.appData\s*=\s*(\{.+?\});',
    r'var\s+initialState\s*=\s*(\{.+?\});',
    r'var\s+pageData\s*=\s*(\{.+?\});',
    # JSON-LD structured data (Schema.org)
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.+?)</script>',
    # Generic JSON in script tags
    r'<script[^>]*type=["\']application/json["\'][^>]*>(.+?)</script>',
]

# Data attributes that commonly contain JSON
DATA_ATTRIBUTES_TO_CHECK = [
    "data-props",
    "data-page",
    "data-react-props",
    "data-initial-props",
    "data-state",
    "data-component-props",
    "data-contractors",
    "data-results",
    "data-items",
]


# =============================================================================
# Scraper Class
# =============================================================================

class GAFScraper:
    """
    Async scraper for GAF contractor directory.
    
    Attributes:
        headless: Whether to run browser in headless mode.
        delay: Seconds to wait between page loads.
    """
    
    def __init__(
        self,
        headless: bool = True,
        delay: float = 2.0
    ):
        """
        Initialize the scraper.
        
        Args:
            headless: Run browser without GUI (default True).
            delay: Delay between page loads in seconds.
        """
        self.headless = headless
        self.delay = delay
        self._captured_data: List[dict] = []
    
    def _get_random_user_agent(self) -> str:
        """Return a random user agent from the configured list."""
        return random.choice(settings.user_agents)
    
    def _build_url(self, zip_code: str, distance: int = 25) -> str:
        """
        Build the GAF search URL for a given zip code.
        
        Args:
            zip_code: The postal code to search.
            distance: Search radius in miles.
        
        Returns:
            str: Complete URL for the search.
        """
        return f"{settings.gaf_base_url}?distance={distance}&zip={zip_code}"
    
    async def _handle_response(self, response: Response) -> None:
        """
        Network response handler for intercepting API calls.
        
        Args:
            response: Playwright Response object.
        """
        try:
            content_type = response.headers.get("content-type", "")
            url = response.url.lower()
            
            # Look for JSON responses that might contain contractor data
            if response.status == 200 and "json" in content_type:
                # Common API patterns
                if any(keyword in url for keyword in ["contractor", "search", "dealer", "locator", "api"]):
                    data = await response.json()
                    print(f"[API] Intercepted data from: {response.url[:80]}...")
                    self._captured_data.append({"url": response.url, "data": data})
        except Exception as e:
            # Silently ignore non-JSON responses
            pass

    async def _extract_ssr_data(self, page: Page, source_zip: str) -> List[ContractorCreate]:
        """
        Extract data embedded in SSR (Server-Side Rendered) HTML.
        
        SSR sites often embed initial state as JSON in:
        1. Script tags with window.__INITIAL_STATE__, __NEXT_DATA__, etc.
        2. <script type="application/json"> or type="application/ld+json"
        3. Data attributes on HTML elements
        
        Args:
            page: Playwright Page object.
            source_zip: The zip code used for this search.
        
        Returns:
            List[ContractorCreate]: Extracted contractors from SSR data.
        """
        print("[INFO] Attempting SSR data extraction...")
        contractors = []
        extracted_json_objects = []
        
        # Get full page HTML
        html_content = await page.content()
        
        # === Strategy 1: Extract JSON from <script> tags ===
        print("[INFO] Checking script tags for embedded JSON...")
        
        for pattern in SSR_SCRIPT_PATTERNS:
            try:
                matches = re.findall(pattern, html_content, re.DOTALL | re.IGNORECASE)
                for match in matches:
                    try:
                        # Clean up the match (remove trailing semicolons, whitespace)
                        json_str = match.strip().rstrip(';')
                        data = json.loads(json_str)
                        extracted_json_objects.append({
                            "source": f"script_pattern: {pattern[:50]}...",
                            "data": data
                        })
                        print(f"[SSR] Found JSON data from script tag pattern")
                    except json.JSONDecodeError:
                        pass
            except Exception as e:
                pass
        
        # === Strategy 2: Check <script type="application/json"> tags directly ===
        try:
            json_scripts = await page.locator('script[type="application/json"], script[type="application/ld+json"]').all()
            for script in json_scripts:
                try:
                    content = await script.inner_text()
                    if content:
                        data = json.loads(content)
                        extracted_json_objects.append({
                            "source": "script[type=application/json]",
                            "data": data
                        })
                        print(f"[SSR] Found JSON data in application/json script tag")
                except:
                    pass
        except:
            pass
        
        # === Strategy 3: Check data attributes on elements ===
        print("[INFO] Checking data attributes for embedded JSON...")
        
        for attr in DATA_ATTRIBUTES_TO_CHECK:
            try:
                elements = await page.locator(f'[{attr}]').all()
                for element in elements:
                    try:
                        attr_value = await element.get_attribute(attr)
                        if attr_value:
                            data = json.loads(attr_value)
                            extracted_json_objects.append({
                                "source": f"data_attr: {attr}",
                                "data": data
                            })
                            print(f"[SSR] Found JSON data in {attr} attribute")
                    except:
                        pass
            except:
                pass
        
        # === Strategy 4: Look for __NEXT_DATA__ script (Next.js specific) ===
        try:
            next_data_script = await page.locator('script#__NEXT_DATA__').first
            if await next_data_script.count() > 0:
                content = await next_data_script.inner_text()
                data = json.loads(content)
                extracted_json_objects.append({
                    "source": "nextjs_data",
                    "data": data
                })
                print(f"[SSR] Found Next.js __NEXT_DATA__")
        except:
            pass
        
        # === Process all extracted JSON objects ===
        print(f"[INFO] Processing {len(extracted_json_objects)} extracted JSON objects...")
        
        for obj in extracted_json_objects:
            contractors.extend(
                self._deep_search_for_contractors(obj["data"], source_zip, obj["source"])
            )
        
        # Deduplicate by company name
        seen_names = set()
        unique_contractors = []
        for c in contractors:
            if c.company_name.lower() not in seen_names:
                seen_names.add(c.company_name.lower())
                unique_contractors.append(c)
        
        print(f"[SSR] Extracted {len(unique_contractors)} unique contractors from SSR data")
        return unique_contractors

    def _deep_search_for_contractors(
        self, 
        data: Any, 
        source_zip: str, 
        source: str,
        depth: int = 0,
        max_depth: int = 10
    ) -> List[ContractorCreate]:
        """
        Recursively search through nested JSON for contractor data.
        
        Handles deeply nested structures common in SSR state.
        
        Args:
            data: JSON data (dict, list, or primitive).
            source_zip: The zip code used for this search.
            source: Description of where this data came from.
            depth: Current recursion depth.
            max_depth: Maximum recursion depth to prevent infinite loops.
        
        Returns:
            List[ContractorCreate]: Extracted contractors.
        """
        if depth > max_depth:
            return []
        
        contractors = []
        
        if isinstance(data, dict):
            # Check if this dict looks like a contractor record
            if self._looks_like_contractor(data):
                contractor = self._extract_contractor_fields(data, source_zip)
                if contractor:
                    contractors.append(contractor)
            
            # Check for common container keys
            contractor_keys = [
                "contractors", "dealers", "results", "items", "data", 
                "businesses", "locations", "providers", "companies",
                "searchResults", "search_results", "pageProps", "props"
            ]
            
            for key in contractor_keys:
                if key in data:
                    contractors.extend(
                        self._deep_search_for_contractors(
                            data[key], source_zip, f"{source}.{key}", depth + 1, max_depth
                        )
                    )
            
            # Also recurse into all values
            for key, value in data.items():
                if key not in contractor_keys and isinstance(value, (dict, list)):
                    contractors.extend(
                        self._deep_search_for_contractors(
                            value, source_zip, f"{source}.{key}", depth + 1, max_depth
                        )
                    )
        
        elif isinstance(data, list):
            for i, item in enumerate(data):
                contractors.extend(
                    self._deep_search_for_contractors(
                        item, source_zip, f"{source}[{i}]", depth + 1, max_depth
                    )
                )
        
        return contractors

    def _looks_like_contractor(self, data: dict) -> bool:
        """
        Heuristic check if a dict looks like a contractor record.
        
        Args:
            data: Dictionary to check.
        
        Returns:
            bool: True if it looks like contractor data.
        """
        if not isinstance(data, dict):
            return False
        
        # Must have some kind of name field
        name_fields = ["name", "companyName", "company_name", "businessName", "title", "dealerName"]
        has_name = any(field in data for field in name_fields)
        
        if not has_name:
            return False
        
        # Should have at least one other contractor-like field
        contractor_fields = [
            "phone", "phoneNumber", "telephone", "address", "street", 
            "city", "state", "zip", "zipCode", "postalCode",
            "website", "url", "rating", "certification", "certificationLevel",
            "latitude", "longitude", "lat", "lng", "distance"
        ]
        
        matching_fields = sum(1 for field in contractor_fields if field in data)
        
        return matching_fields >= 2  # At least 2 contractor-like fields
    
    def _parse_api_data(self, raw_data: List[dict], source_zip: str) -> List[ContractorCreate]:
        """
        Parse intercepted API data into ContractorCreate models.
        
        Args:
            raw_data: List of captured API responses.
            source_zip: The zip code used for this search.
        
        Returns:
            List[ContractorCreate]: Validated contractor objects.
        """
        contractors = []
        
        for item in raw_data:
            data = item.get("data", {})
            
            # Handle various JSON structures
            # The actual structure depends on GAF's API - we try common patterns
            records = []
            
            if isinstance(data, list):
                records = data
            elif isinstance(data, dict):
                # Common patterns: data.results, data.contractors, data.dealers, data.items
                for key in ["results", "contractors", "dealers", "items", "data", "records"]:
                    if key in data and isinstance(data[key], list):
                        records = data[key]
                        break
                if not records and "name" in data:
                    # Single contractor object
                    records = [data]
            
            for record in records:
                try:
                    contractor = self._extract_contractor_fields(record, source_zip)
                    if contractor:
                        contractors.append(contractor)
                except Exception as e:
                    print(f"[WARN] Could not parse record: {e}")
        
        return contractors
    
    def _extract_contractor_fields(
        self, 
        record: dict, 
        source_zip: str
    ) -> Optional[ContractorCreate]:
        """
        Extract contractor fields from a raw API record.
        
        Handles various field naming conventions.
        
        Args:
            record: Raw dictionary from API response.
            source_zip: The zip code used for this search.
        
        Returns:
            Optional[ContractorCreate]: Validated contractor or None if invalid.
        """
        if not isinstance(record, dict):
            return None
        
        # Try various field name patterns
        name = (
            record.get("name") or 
            record.get("companyName") or 
            record.get("company_name") or
            record.get("businessName") or
            record.get("title") or
            ""
        )
        
        if not name:
            return None
        
        phone = (
            record.get("phone") or 
            record.get("phoneNumber") or 
            record.get("phone_number") or
            record.get("telephone") or
            None
        )
        
        # Address handling
        address_parts = []
        if record.get("address"):
            if isinstance(record["address"], str):
                address_parts.append(record["address"])
            elif isinstance(record["address"], dict):
                addr = record["address"]
                if addr.get("street"):
                    address_parts.append(addr["street"])
                if addr.get("line1"):
                    address_parts.append(addr["line1"])
        if record.get("street"):
            address_parts.append(record["street"])
        if record.get("addressLine1"):
            address_parts.append(record["addressLine1"])
        
        address = ", ".join(address_parts) if address_parts else None
        
        city = (
            record.get("city") or
            (record.get("address", {}).get("city") if isinstance(record.get("address"), dict) else None) or
            None
        )
        
        state = (
            record.get("state") or
            record.get("stateProvince") or
            (record.get("address", {}).get("state") if isinstance(record.get("address"), dict) else None) or
            None
        )
        
        zip_code = (
            record.get("zip") or
            record.get("zipCode") or
            record.get("postalCode") or
            (record.get("address", {}).get("zip") if isinstance(record.get("address"), dict) else None) or
            None
        )
        
        website = (
            record.get("website") or
            record.get("url") or
            record.get("websiteUrl") or
            None
        )
        
        certification = (
            record.get("certification") or
            record.get("certificationLevel") or
            record.get("level") or
            record.get("tier") or
            None
        )
        
        rating = record.get("rating") or record.get("averageRating")
        if rating:
            try:
                rating = float(rating)
            except (ValueError, TypeError):
                rating = None
        
        lat = record.get("latitude") or record.get("lat")
        lng = record.get("longitude") or record.get("lng") or record.get("lon")
        
        try:
            lat = float(lat) if lat else None
            lng = float(lng) if lng else None
        except (ValueError, TypeError):
            lat, lng = None, None
        
        gaf_id = (
            record.get("id") or
            record.get("contractorId") or
            record.get("dealerId") or
            None
        )
        if gaf_id:
            gaf_id = str(gaf_id)
        
        try:
            return ContractorCreate(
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
                latitude=lat,
                longitude=lng,
                source_zip_code=source_zip,
                raw_data=record,
            )
        except ValidationError as e:
            print(f"[WARN] Validation error for {name}: {e}")
            return None
    
    async def _scrape_dom_fallback(
        self, 
        page: Page, 
        source_zip: str
    ) -> List[ContractorCreate]:
        """
        Fallback DOM scraping when API interception fails.
        
        Parses contractor cards directly from the HTML.
        
        Args:
            page: Playwright Page object.
            source_zip: The zip code used for this search.
        
        Returns:
            List[ContractorCreate]: Extracted contractors.
        """
        print("[INFO] Attempting DOM fallback scraping...")
        contractors = []
        
        # Wait for content to load
        await asyncio.sleep(3)
        
        # Debug: Save screenshot for inspection
        try:
            await page.screenshot(path="data/debug_screenshot.png")
            print("[DEBUG] Saved screenshot to data/debug_screenshot.png")
        except Exception as e:
            print(f"[WARN] Could not save screenshot: {e}")
        
        # GAF-specific selectors based on common patterns
        selectors_to_try = [
            # GAF specific patterns
            "[data-testid*='contractor']",
            "[data-contractor]",
            ".contractor-result",
            ".contractor-card",
            ".dealer-result",
            ".dealer-card",
            ".search-result-card",
            # Generic patterns
            "[class*='ContractorCard']",
            "[class*='contractor-card']",
            "[class*='result-card']",
            "[class*='ResultCard']",
            "article[class*='result']",
            "div[class*='result'] > div",
            # List items
            "ul[class*='result'] > li",
            "ul[class*='contractor'] > li",
        ]
        
        for selector in selectors_to_try:
            try:
                elements = await page.locator(selector).all()
                if elements and len(elements) > 0:
                    print(f"[INFO] Found {len(elements)} elements with selector: {selector}")
                    
                    for element in elements:
                        try:
                            # Try to get data from data attributes
                            for attr in ["data-contractor", "data-result", "data-item"]:
                                data_attr = await element.get_attribute(attr)
                                if data_attr:
                                    try:
                                        record = json.loads(data_attr)
                                        contractor = self._extract_contractor_fields(record, source_zip)
                                        if contractor:
                                            contractors.append(contractor)
                                            continue
                                    except json.JSONDecodeError:
                                        pass
                            
                            # Scrape visible content
                            text_content = await element.inner_text()
                            if not text_content or len(text_content) < 5:
                                continue
                            
                            # Try multiple heading selectors
                            name = None
                            for heading_sel in ["h2", "h3", "h4", "h5", "[class*='name']", "[class*='title']", "strong", "b"]:
                                try:
                                    name_el = element.locator(heading_sel).first
                                    if await name_el.count() > 0:
                                        name = await name_el.inner_text()
                                        if name and len(name.strip()) > 2:
                                            break
                                except:
                                    pass
                            
                            # If still no name, try first line of text
                            if not name and text_content:
                                lines = [l.strip() for l in text_content.split('\n') if l.strip()]
                                if lines:
                                    name = lines[0]
                            
                            if name and len(name.strip()) > 2:
                                # Try to extract phone
                                import re
                                phone_match = re.search(r'[\(]?\d{3}[\)]?[-.\s]?\d{3}[-.\s]?\d{4}', text_content)
                                phone = phone_match.group(0) if phone_match else None
                                
                                contractor = ContractorCreate(
                                    company_name=name.strip()[:255],
                                    phone=phone,
                                    source_zip_code=source_zip,
                                    raw_data={"scraped_text": text_content[:1000]},
                                )
                                contractors.append(contractor)
                                print(f"[DEBUG] Extracted: {name.strip()[:50]}")
                        except Exception as e:
                            print(f"[WARN] Error parsing element: {e}")
                    
                    if contractors:
                        break  # Found contractors, stop trying other selectors
            except Exception as e:
                continue
        
        # If still no contractors, try to get all visible text blocks
        if not contractors:
            print("[INFO] Trying broad text extraction...")
            try:
                # Look for any substantial text blocks that might be contractor info
                all_divs = await page.locator("main div, section div").all()
                for div in all_divs[:50]:  # Limit to avoid too many checks
                    try:
                        text = await div.inner_text()
                        if text and "roofing" in text.lower() and len(text) > 50:
                            print(f"[DEBUG] Found potential contractor text: {text[:100]}...")
                    except:
                        pass
            except:
                pass
        
        return contractors
    
    async def scrape_zip_code(self, zip_code: str) -> ScrapeResult:
        """
        Scrape contractors for a single zip code.
        
        Args:
            zip_code: Postal code to search.
        
        Returns:
            ScrapeResult: Summary of the scrape operation.
        """
        start_time = time.time()
        result = ScrapeResult(zip_code=zip_code)
        self._captured_data = []  # Reset captured data
        
        print(f"\n{'='*60}")
        print(f"Scraping ZIP: {zip_code}")
        print(f"{'='*60}")
        
        try:
            async with async_playwright() as p:
                # Launch with stealth settings to bypass anti-bot detection
                browser = await p.chromium.launch(
                    headless=self.headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--disable-features=IsolateOrigins,site-per-process",
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-accelerated-2d-canvas",
                        "--disable-gpu",
                    ]
                )
                
                # Create context with realistic browser fingerprint
                context = await browser.new_context(
                    user_agent=self._get_random_user_agent(),
                    viewport={"width": 1920, "height": 1080},
                    locale="en-US",
                    timezone_id="America/New_York",
                    geolocation={"latitude": 40.7128, "longitude": -74.0060},  # NYC
                    permissions=["geolocation"],
                    java_script_enabled=True,
                    bypass_csp=True,
                )
                
                # Anti-detection: Override navigator.webdriver
                await context.add_init_script("""
                    Object.defineProperty(navigator, 'webdriver', {
                        get: () => undefined
                    });
                    Object.defineProperty(navigator, 'plugins', {
                        get: () => [1, 2, 3, 4, 5]
                    });
                    Object.defineProperty(navigator, 'languages', {
                        get: () => ['en-US', 'en']
                    });
                    window.chrome = { runtime: {} };
                """)
                
                page = await context.new_page()
                
                # Set up network interception
                page.on("response", self._handle_response)
                
                # Navigate to search page
                url = self._build_url(zip_code)
                print(f"[INFO] Navigating to: {url}")
                
                await page.goto(url, wait_until="domcontentloaded", timeout=settings.request_timeout_ms)
                
                # Wait for dynamic content
                await asyncio.sleep(3)
                
                # GAF-specific: Find and fill the ZIP code input, then submit
                try:
                    # Multiple possible selectors for the ZIP input
                    zip_selectors = [
                        "input[placeholder*='ZIP' i]",
                        "input[placeholder*='zip' i]",
                        "input[name*='zip' i]",
                        "input[id*='zip' i]",
                        "input[aria-label*='zip' i]",
                        "input[type='text']",
                    ]
                    
                    for selector in zip_selectors:
                        zip_input = page.locator(selector).first
                        if await zip_input.count() > 0:
                            print(f"[INFO] Found ZIP input with selector: {selector}")
                            await zip_input.click()
                            await zip_input.fill("")
                            await zip_input.fill(zip_code)
                            await asyncio.sleep(1)
                            
                            # Try to find and click search button
                            search_btn_selectors = [
                                "button[type='submit']",
                                "button:has-text('Search')",
                                "button:has-text('Find')",
                                "input[type='submit']",
                                "[class*='search'] button",
                            ]
                            
                            for btn_sel in search_btn_selectors:
                                btn = page.locator(btn_sel).first
                                if await btn.count() > 0:
                                    print(f"[INFO] Clicking search button: {btn_sel}")
                                    await btn.click()
                                    break
                            else:
                                # No button found, try pressing Enter
                                await page.keyboard.press("Enter")
                            
                            await asyncio.sleep(5)
                            break
                except Exception as e:
                    print(f"[WARN] Could not interact with search form: {e}")
                
                # Wait for network to settle
                try:
                    await page.wait_for_load_state("networkidle", timeout=15000)
                except:
                    pass
                
                # Additional wait for JS rendering
                await asyncio.sleep(3)
                
                # ============================================
                # DATA EXTRACTION PIPELINE (3-tier fallback)
                # ============================================
                
                # Plan A: Process captured API data (XHR/Fetch interception)
                contractors = self._parse_api_data(self._captured_data, zip_code)
                
                if contractors:
                    print(f"[PLAN A] API interception successful: {len(contractors)} contractors")
                else:
                    print("[PLAN A] No API data captured")
                    
                    # Plan B: Extract SSR-embedded JSON from HTML
                    contractors = await self._extract_ssr_data(page, zip_code)
                    
                    if contractors:
                        print(f"[PLAN B] SSR extraction successful: {len(contractors)} contractors")
                    else:
                        print("[PLAN B] No SSR data found")
                        
                        # Plan C: DOM scraping fallback
                        print("[PLAN C] Attempting DOM scraping fallback...")
                        contractors = await self._scrape_dom_fallback(page, zip_code)
                        
                        if contractors:
                            print(f"[PLAN C] DOM scraping successful: {len(contractors)} contractors")
                        else:
                            print("[PLAN C] No contractors found via DOM scraping")
                
                result.contractors_found = len(contractors)
                print(f"[INFO] Found {result.contractors_found} contractors")
                
                # Save to database
                if contractors:
                    saved_count = await bulk_upsert_contractors(contractors)
                    result.contractors_saved = saved_count
                    print(f"[INFO] Saved {saved_count} contractors to database")
                
                await browser.close()
        
        except Exception as e:
            error_msg = f"Error scraping {zip_code}: {str(e)}"
            print(f"[ERROR] {error_msg}")
            result.errors.append(error_msg)
        
        result.duration_seconds = time.time() - start_time
        print(f"[INFO] Completed in {result.duration_seconds:.2f}s")
        
        return result
    
    async def scrape_multiple(
        self, 
        zip_codes: List[str],
        max_concurrent: int = 1
    ) -> List[ScrapeResult]:
        """
        Scrape multiple zip codes with rate limiting.
        
        Args:
            zip_codes: List of postal codes to scrape.
            max_concurrent: Maximum concurrent scrapes (default 1 for politeness).
        
        Returns:
            List[ScrapeResult]: Results for each zip code.
        """
        results = []
        semaphore = asyncio.Semaphore(max_concurrent)
        
        async def scrape_with_limit(zip_code: str) -> ScrapeResult:
            async with semaphore:
                result = await self.scrape_zip_code(zip_code)
                await asyncio.sleep(self.delay)  # Polite delay
                return result
        
        # Run scrapes
        tasks = [scrape_with_limit(zc) for zc in zip_codes]
        results = await asyncio.gather(*tasks)
        
        return results


# =============================================================================
# CLI Entry Point
# =============================================================================

async def main(zip_codes: Optional[List[str]] = None) -> List[ScrapeResult]:
    """
    Main entry point for the scraper.
    
    Args:
        zip_codes: List of zip codes to scrape. Defaults to settings.default_zip_codes.
    
    Returns:
        List[ScrapeResult]: Scrape results for all zip codes.
    """
    if zip_codes is None:
        zip_codes = settings.default_zip_codes
    
    print("="*60)
    print("GAF Contractor Scraper")
    print(f"Target ZIP codes: {zip_codes}")
    print("="*60)
    
    # Initialize database
    await init_db()
    
    # Run scraper
    scraper = GAFScraper(
        headless=settings.headless,
        delay=settings.scrape_delay_seconds,
    )
    
    results = await scraper.scrape_multiple(zip_codes)
    
    # Summary
    print("\n" + "="*60)
    print("SCRAPE SUMMARY")
    print("="*60)
    total_found = sum(r.contractors_found for r in results)
    total_saved = sum(r.contractors_saved for r in results)
    total_errors = sum(len(r.errors) for r in results)
    
    for r in results:
        status = "OK" if not r.errors else "ERROR"
        print(f"  {r.zip_code}: Found={r.contractors_found}, Saved={r.contractors_saved}, Status={status}")
    
    print(f"\nTOTAL: Found={total_found}, Saved={total_saved}, Errors={total_errors}")
    
    return results


if __name__ == "__main__":
    import sys
    
    # Accept zip codes as command line arguments
    zip_codes = sys.argv[1:] if len(sys.argv) > 1 else None
    asyncio.run(main(zip_codes))
