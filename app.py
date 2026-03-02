"""
Streamlit Dashboard for GAF Contractor Data Visualization.

Provides a professional UI to:
1. View scraped contractor data
2. Trigger new scrapes
3. Verify data correctness
4. Export data
5. View enrichment results (Owner, BBB, Reviews)
"""

import asyncio
import json
import pandas as pd
import streamlit as st
from datetime import datetime
from typing import List, Optional, Any

# Import our modules
from src.database import (
    init_db, 
    get_all_contractors, 
    get_contractor_count,
    get_unique_zip_codes,
)
from src.scraper import GAFScraper, main as run_scraper
from src.config import settings


# =============================================================================
# Streamlit Page Configuration
# =============================================================================

st.set_page_config(
    page_title="GAF Contractor Intelligence",
    page_icon="🏠",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom CSS for professional appearance
st.markdown("""
<style>
    .main-header {
        font-size: 2.5rem;
        font-weight: 700;
        color: #1E3A5F;
        margin-bottom: 1rem;
    }
    .metric-card {
        background-color: #f8f9fa;
        border-radius: 10px;
        padding: 1rem;
        text-align: center;
    }
    .stDataFrame {
        border-radius: 10px;
    }
    .success-box {
        padding: 1rem;
        background-color: #d4edda;
        border-radius: 5px;
        border-left: 4px solid #28a745;
    }
    .info-box {
        padding: 1rem;
        background-color: #d1ecf1;
        border-radius: 5px;
        border-left: 4px solid #17a2b8;
    }
</style>
""", unsafe_allow_html=True)


# =============================================================================
# Helper Functions
# =============================================================================

def run_async(coro):
    """Helper to run async functions in Streamlit."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def parse_json_field(data: Any) -> dict:
    """Safely parse a JSON field that may be string or dict."""
    if data is None:
        return {}
    if isinstance(data, str):
        try:
            return json.loads(data)
        except (json.JSONDecodeError, TypeError):
            return {}
    elif isinstance(data, dict):
        return data
    return {}


def contractors_to_dataframe(contractors, include_enrichment: bool = False) -> pd.DataFrame:
    """
    Convert contractor ORM objects to a pandas DataFrame.
    
    Args:
        contractors: List of ContractorDB objects.
        include_enrichment: Whether to include enrichment columns.
    
    Returns:
        pd.DataFrame: Formatted contractor data.
    """
    if not contractors:
        return pd.DataFrame()
    
    data = []
    for c in contractors:
        # Parse raw_data for additional fields
        raw = parse_json_field(c.raw_data)
        
        row = {
            "ID": c.id,
            "Company Name": c.company_name,
            "Phone": c.phone or "N/A",
            "City": c.city or "N/A",
            "State": c.state or "N/A",
            "Rating": c.rating if c.rating else None,
            "Reviews": raw.get("review_count", "N/A"),
            "Distance (mi)": raw.get("distance_mi", "N/A"),
            "Certification": c.certification_level or "N/A",
            "Awards": ", ".join(raw.get("awards", [])) if raw.get("awards") else "None",
            "Source ZIP": c.source_zip_code,
        }
        
        # Add enrichment columns if toggle is enabled
        if include_enrichment:
            enrichment_status = getattr(c, 'enrichment_status', None) or "PENDING"
            enrichment_data = parse_json_field(getattr(c, 'enrichment_data', None))
            
            row["Enrich Status"] = enrichment_status
            
            # Contractor Summary info
            summary = enrichment_data.get("contractor_summary", {})
            summary_text = summary.get("summary", "")
            # Truncate summary for table display (first 100 chars)
            row["Summary"] = (summary_text[:100] + "...") if len(summary_text) > 100 else (summary_text or "—")
            row["Market Focus"] = summary.get("market_focus", "—")
            row["Service Tier"] = summary.get("service_tier", "—")
            row["Company Size"] = summary.get("company_size", "—")
            
            # Owner info
            owner = enrichment_data.get("owner", {})
            row["Owner Name"] = owner.get("name", "—")
            
            # BBB info
            bbb = enrichment_data.get("bbb", {})
            row["BBB Rating"] = bbb.get("rating", "—")
            row["BBB Accredited"] = "Yes" if bbb.get("accredited") else ("No" if bbb.get("accredited") is False else "—")
            
            # Reviews info
            reviews = enrichment_data.get("reviews", {})
            row["Google Rating"] = reviews.get("google_rating", "—")
            row["Google Reviews"] = reviews.get("google_review_count", "—")
            row["Sentiment"] = reviews.get("sentiment_summary", "—")
            
            # Website from enrichment (may be different from scraped)
            row["Enriched Website"] = enrichment_data.get("website", "—")
        
        data.append(row)
    
    return pd.DataFrame(data)


def get_enrichment_stats_sync(contractors) -> dict:
    """
    Calculate enrichment statistics from contractor list.
    
    Args:
        contractors: List of ContractorDB objects.
    
    Returns:
        dict: Statistics about enrichment status.
    """
    stats = {
        "PENDING": 0,
        "PROCESSING": 0,
        "COMPLETED": 0,
        "FAILED": 0,
        "NO_RESULTS": 0,
    }
    
    master_elite_enriched = 0
    master_elite_total = 0
    
    for c in contractors:
        status = getattr(c, 'enrichment_status', None) or "PENDING"
        stats[status] = stats.get(status, 0) + 1
        
        # Track Master Elite specifically
        cert = c.certification_level or ""
        if "master elite" in cert.lower():
            master_elite_total += 1
            if status == "COMPLETED":
                master_elite_enriched += 1
    
    return {
        "status_counts": stats,
        "total": len(contractors),
        "master_elite_total": master_elite_total,
        "master_elite_enriched": master_elite_enriched,
    }


# =============================================================================
# Initialize Database
# =============================================================================

# Ensure DB is initialized
if "db_initialized" not in st.session_state:
    run_async(init_db())
    st.session_state.db_initialized = True


# =============================================================================
# Sidebar - Controls
# =============================================================================

with st.sidebar:
    st.image("https://www.gaf.com/favicon.ico", width=50)
    st.title("Controls")
    st.markdown("---")
    
    # Scrape Controls
    st.subheader("Scrape New Data")
    
    zip_input = st.text_input(
        "ZIP Code(s)",
        value="10013",
        help="Enter one or more ZIP codes separated by commas"
    )
    
    headless_mode = st.checkbox("Headless Mode", value=True, help="Run browser without GUI")
    
    if st.button("Run Scraper", type="primary", use_container_width=True):
        zip_codes = [z.strip() for z in zip_input.split(",") if z.strip()]
        
        if zip_codes:
            with st.spinner(f"Scraping {len(zip_codes)} ZIP code(s)..."):
                try:
                    # Update settings
                    settings.headless = headless_mode
                    
                    # Run scraper
                    results = run_async(run_scraper(zip_codes))
                    
                    # Show results
                    total_found = sum(r.contractors_found for r in results)
                    total_saved = sum(r.contractors_saved for r in results)
                    
                    st.success(f"Scrape complete! Found: {total_found}, Saved: {total_saved}")
                    
                    # Force refresh
                    st.rerun()
                    
                except Exception as e:
                    st.error(f"Scrape failed: {str(e)}")
        else:
            st.warning("Please enter at least one ZIP code")
    
    st.markdown("---")
    
    # Filter Controls
    st.subheader("Filter Data")
    
    available_zips = run_async(get_unique_zip_codes())
    available_zips = ["All"] + available_zips
    
    selected_zip = st.selectbox(
        "Filter by Source ZIP",
        options=available_zips,
        index=0
    )
    
    st.markdown("---")
    
    # Enrichment Toggle
    st.subheader("Enrichment Data")
    
    show_enrichment = st.toggle(
        "Show Enrichment Results",
        value=True,
        help="Display owner, BBB rating, and review data from web enrichment"
    )
    
    # Filter by enrichment status
    if show_enrichment:
        enrichment_filter = st.selectbox(
            "Filter by Enrichment Status",
            options=["All", "COMPLETED", "PENDING", "PROCESSING", "FAILED", "NO_RESULTS"],
            index=0,
            help="Filter contractors by their enrichment status"
        )
    else:
        enrichment_filter = "All"
    
    st.markdown("---")
    
    # Info
    st.caption("Built for Instalily Interview")
    st.caption(f"Last updated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")


# =============================================================================
# Main Content
# =============================================================================

st.markdown('<h1 class="main-header">GAF Contractor Intelligence Dashboard</h1>', unsafe_allow_html=True)

# Fetch contractors once for reuse
filter_zip = None if selected_zip == "All" else selected_zip
contractors = run_async(get_all_contractors(zip_code=filter_zip))

# Apply enrichment status filter if enabled
if show_enrichment and enrichment_filter != "All":
    contractors = [
        c for c in contractors 
        if (getattr(c, 'enrichment_status', None) or "PENDING") == enrichment_filter
    ]

# Calculate stats
enrichment_stats = get_enrichment_stats_sync(contractors) if show_enrichment else None
total_contractors = len(contractors)
unique_zips = len(run_async(get_unique_zip_codes()))

# Metrics Row - changes based on enrichment toggle
if show_enrichment:
    col1, col2, col3, col4, col5 = st.columns(5)
    
    with col1:
        st.metric(
            label="Total Contractors",
            value=total_contractors,
            help="Total number of contractors (filtered)"
        )
    
    with col2:
        completed = enrichment_stats["status_counts"].get("COMPLETED", 0)
        st.metric(
            label="Enriched",
            value=completed,
            delta=f"{(completed/total_contractors*100):.0f}%" if total_contractors > 0 else "0%",
            help="Contractors with completed enrichment"
        )
    
    with col3:
        pending = enrichment_stats["status_counts"].get("PENDING", 0)
        st.metric(
            label="Pending",
            value=pending,
            help="Contractors awaiting enrichment"
        )
    
    with col4:
        failed = enrichment_stats["status_counts"].get("FAILED", 0) + enrichment_stats["status_counts"].get("NO_RESULTS", 0)
        st.metric(
            label="Failed/No Results",
            value=failed,
            help="Enrichment failed or no results found"
        )
    
    with col5:
        me_total = enrichment_stats["master_elite_total"]
        me_enriched = enrichment_stats["master_elite_enriched"]
        st.metric(
            label="Master Elite Enriched",
            value=f"{me_enriched}/{me_total}",
            help="GAF Master Elite contractors enriched (priority tier)"
        )
else:
    col1, col2, col3, col4 = st.columns(4)
    
    with col1:
        st.metric(
            label="Total Contractors",
            value=total_contractors,
            help="Total number of contractors in database"
        )
    
    with col2:
        st.metric(
            label="ZIP Codes Scraped",
            value=unique_zips,
            help="Number of unique ZIP codes in database"
        )
    
    with col3:
        st.metric(
            label="Current Filter",
            value=selected_zip,
            help="Currently applied ZIP code filter"
        )
    
    with col4:
        st.metric(
            label="Database",
            value="SQLite",
            help="Current database backend"
        )

st.markdown("---")

# Data Table
if show_enrichment:
    st.subheader("Contractor Data with Enrichment")
else:
    st.subheader("Contractor Data")

df = contractors_to_dataframe(contractors, include_enrichment=show_enrichment)

if not df.empty:
    # Search/Filter
    search_term = st.text_input("Search contractors...", placeholder="Type to search by name, city, etc.")
    
    if search_term:
        mask = df.apply(lambda row: row.astype(str).str.contains(search_term, case=False).any(), axis=1)
        df = df[mask]
    
    # Configure columns based on enrichment toggle
    column_config = {
        "Rating": st.column_config.NumberColumn("Rating", format="%.1f"),
    }
    
    if show_enrichment:
        column_config.update({
            "Google Rating": st.column_config.NumberColumn("Google Rating", format="%.1f"),
            "Enrich Status": st.column_config.TextColumn(
                "Enrich Status",
                help="COMPLETED = Success, PENDING = Not yet processed, FAILED = Error, NO_RESULTS = No data found"
            ),
            "BBB Rating": st.column_config.TextColumn("BBB Rating", help="Better Business Bureau letter grade"),
            "Sentiment": st.column_config.TextColumn("Sentiment", width="large"),
            "Enriched Website": st.column_config.LinkColumn("Enriched Website"),
        })
    
    st.dataframe(
        df,
        use_container_width=True,
        height=500,
        column_config=column_config,
    )
    
    # Export Options
    st.markdown("---")
    col1, col2, col3 = st.columns([1, 1, 2])
    
    with col1:
        csv_data = df.to_csv(index=False)
        filename_suffix = "_enriched" if show_enrichment else ""
        st.download_button(
            label="Download CSV",
            data=csv_data,
            file_name=f"gaf_contractors{filename_suffix}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv",
            mime="text/csv",
            use_container_width=True
        )
    
    with col2:
        json_data = df.to_json(orient="records", indent=2)
        st.download_button(
            label="Download JSON",
            data=json_data,
            file_name=f"gaf_contractors{filename_suffix}_{datetime.now().strftime('%Y%m%d_%H%M')}.json",
            mime="application/json",
            use_container_width=True
        )

else:
    st.info("No contractors found. Use the sidebar to run a scrape.")
    
    st.markdown("""
    ### Getting Started
    1. Enter a ZIP code in the sidebar (e.g., `10013`)
    2. Click **Run Scraper**
    3. View the results in this table
    """)

# Detailed Data Viewer (Expandable)
st.markdown("---")

if show_enrichment:
    with st.expander("View Enrichment Details", expanded=False):
        if contractors:
            selected_id = st.selectbox(
                "Select Contractor",
                options=[c.id for c in contractors],
                format_func=lambda x: next((c.company_name for c in contractors if c.id == x), str(x)),
                key="enrichment_selector"
            )
            
            selected_contractor = next((c for c in contractors if c.id == selected_id), None)
            
            if selected_contractor:
                enrichment_data = parse_json_field(getattr(selected_contractor, 'enrichment_data', None))
                enrichment_status = getattr(selected_contractor, 'enrichment_status', None) or "PENDING"
                enrichment_notes = getattr(selected_contractor, 'enrichment_notes', None)
                
                # Status badge
                status_colors = {
                    "COMPLETED": "green",
                    "PENDING": "orange",
                    "PROCESSING": "blue",
                    "FAILED": "red",
                    "NO_RESULTS": "gray",
                }
                st.markdown(f"**Status:** :{status_colors.get(enrichment_status, 'gray')}[{enrichment_status}]")
                
                if enrichment_notes:
                    st.caption(f"Notes: {enrichment_notes}")
                
                if enrichment_data:
                    # Contractor Summary Section (if available)
                    contractor_summary = enrichment_data.get("contractor_summary", {})
                    if contractor_summary and contractor_summary.get("summary"):
                        st.markdown("##### Contractor Summary")
                        st.info(contractor_summary.get("summary", "No summary available"))
                        
                        # Summary details in columns
                        sum_col1, sum_col2, sum_col3 = st.columns(3)
                        with sum_col1:
                            st.write(f"**Market Focus:** {contractor_summary.get('market_focus', 'N/A')}")
                            st.write(f"**Service Tier:** {contractor_summary.get('service_tier', 'N/A')}")
                        with sum_col2:
                            st.write(f"**Company Size:** {contractor_summary.get('company_size', 'N/A')}")
                            st.write(f"**Years in Business:** {contractor_summary.get('years_in_business', 'N/A')}")
                        with sum_col3:
                            st.write(f"**Typical Project:** {contractor_summary.get('typical_project_size', 'N/A')}")
                            st.write(f"**Service Area:** {contractor_summary.get('service_area', 'N/A')}")
                        
                        # Specializations
                        specs = contractor_summary.get("specializations", [])
                        if specs:
                            st.write(f"**Specializations:** {', '.join(specs)}")
                        
                        st.markdown("---")
                    
                    col1, col2 = st.columns(2)
                    
                    with col1:
                        st.markdown("##### Owner Information")
                        owner = enrichment_data.get("owner", {})
                        st.write(f"**Name:** {owner.get('name', 'Not found')}")
                        st.write(f"**Title:** {owner.get('title', 'Not found')}")
                        st.write(f"**Confidence:** {owner.get('confidence', 0):.0%}")
                        
                        st.markdown("##### BBB Information")
                        bbb = enrichment_data.get("bbb", {})
                        st.write(f"**Rating:** {bbb.get('rating', 'Not found')}")
                        st.write(f"**Accredited:** {'Yes' if bbb.get('accredited') else 'No' if bbb.get('accredited') is False else 'Unknown'}")
                        st.write(f"**Years in Business:** {bbb.get('years_in_business', 'Unknown')}")
                    
                    with col2:
                        st.markdown("##### Review Information")
                        reviews = enrichment_data.get("reviews", {})
                        st.write(f"**Google Rating:** {reviews.get('google_rating', 'N/A')}")
                        st.write(f"**Google Reviews:** {reviews.get('google_review_count', 'N/A')}")
                        st.write(f"**Yelp Rating:** {reviews.get('yelp_rating', 'N/A')}")
                        st.write(f"**Sentiment:** {reviews.get('sentiment_summary', 'Not available')}")
                        
                        st.markdown("##### Website")
                        website = enrichment_data.get("website")
                        if website:
                            st.write(f"[{website}]({website})")
                        else:
                            st.write("Not found")
                    
                    # Raw Reviews Section
                    raw_reviews = reviews.get("raw_reviews", [])
                    if raw_reviews:
                        st.markdown("---")
                        st.markdown(f"##### Raw Reviews ({len(raw_reviews)} found)")
                        
                        # Display reviews in a nice format
                        for i, review in enumerate(raw_reviews[:20]):  # Show first 20 in UI
                            with st.container():
                                # Review header with source and rating
                                source = review.get("source", "unknown").title()
                                rating = review.get("rating")
                                rating_str = f" - {rating}/5 stars" if rating else ""
                                
                                st.markdown(f"**Review {i+1}** ({source}{rating_str})")
                                st.caption(review.get("text", "No text"))
                                
                                if review.get("author"):
                                    st.caption(f"— {review.get('author')}")
                                
                                st.markdown("")  # Spacer
                        
                        if len(raw_reviews) > 20:
                            st.info(f"Showing 20 of {len(raw_reviews)} reviews. See full JSON for all reviews.")
                    else:
                        st.info("No raw reviews extracted. Consider using a dedicated reviews API for more detailed review data.")
                    
                    # Source URLs
                    st.markdown("---")
                    source_urls = enrichment_data.get("source_urls", [])
                    if source_urls:
                        st.markdown("##### Source URLs")
                        for url in source_urls[:5]:  # Limit to 5
                            st.write(f"- [{url[:60]}...]({url})" if len(url) > 60 else f"- [{url}]({url})")
                    
                    # Full JSON view
                    with st.expander("View Raw Enrichment JSON"):
                        st.json(enrichment_data)
                else:
                    st.info("No enrichment data available for this contractor")
        else:
            st.info("No contractors to display")

with st.expander("View Raw Scrape Data (JSON)", expanded=False):
    if contractors:
        selected_id_raw = st.selectbox(
            "Select Contractor",
            options=[c.id for c in contractors],
            format_func=lambda x: next((c.company_name for c in contractors if c.id == x), str(x)),
            key="raw_data_selector"
        )
        
        selected_contractor = next((c for c in contractors if c.id == selected_id_raw), None)
        
        if selected_contractor and selected_contractor.raw_data:
            st.json(selected_contractor.raw_data)
        else:
            st.info("No raw data available for this contractor")
    else:
        st.info("No contractors to display")

# Footer
st.markdown("---")
st.caption("GAF Contractor Intelligence Platform | Instalily Interview Case Study")
