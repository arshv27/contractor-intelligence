"""
Sales Intelligence Dashboard
============================
Single-lead view for sales reps on calls.
Sidebar with clickable contractor cards.
"""

import streamlit as st
import sqlite3
import pandas as pd
import json

from src.config import DB_PATH

# ============================================================================
# Page Configuration
# ============================================================================

st.set_page_config(
    page_title="Sales Intel",
    page_icon="🎯",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Custom CSS
st.markdown("""
<style>
    #MainMenu {visibility: hidden;}
    footer {visibility: hidden;}
    header {visibility: hidden;}
    
    .block-container {
        padding-top: 1.5rem;
        padding-bottom: 2rem;
    }
    
    /* Sidebar card styling */
    .contractor-card {
        background: white;
        border-radius: 8px;
        padding: 12px;
        margin-bottom: 8px;
        border-left: 3px solid #e0e0e0;
        cursor: pointer;
    }
    
    .contractor-card.active {
        border-left-color: #2563eb;
        background: #eff6ff;
    }
    
    .contractor-card:hover {
        background: #f8fafc;
    }
    
    /* Sidebar styling */
    section[data-testid="stSidebar"] {
        background: #f8fafc;
    }
    
    section[data-testid="stSidebar"] .block-container {
        padding-top: 1rem;
    }
</style>
""", unsafe_allow_html=True)


# ============================================================================
# Data Loading
# ============================================================================

@st.cache_data(ttl=30)
def load_data():
    """Load contractors with their AI-generated insights."""
    conn = sqlite3.connect(str(DB_PATH))
    
    query = """
    SELECT 
        c.id, 
        c.company_name, 
        c.city, 
        c.state, 
        c.certification_level, 
        c.rating, 
        c.website,
        c.phone,
        c.enrichment_data,
        i.content as insight_json
    FROM contractors c
    INNER JOIN insights i ON c.id = i.contractor_id
    WHERE i.insight_type = 'SALES_STRATEGY'
      AND c.enrichment_status = 'COMPLETED'
    ORDER BY 
        CASE 
            WHEN c.certification_level LIKE '%Master Elite%' THEN 1
            WHEN c.certification_level LIKE '%Certified%' THEN 2
            ELSE 3
        END,
        c.rating DESC NULLS LAST
    """
    
    df = pd.read_sql(query, conn)
    conn.close()
    
    def parse_json(json_str):
        try:
            return json.loads(json_str) if json_str else {}
        except:
            return {}
    
    df['insight'] = df['insight_json'].apply(parse_json)
    df['enrichment'] = df['enrichment_data'].apply(parse_json)
    return df


def get_enrichment_tags(enrichment: dict) -> dict:
    """Extract tags from enrichment data."""
    summary = enrichment.get('contractor_summary', {})
    return {
        'market_focus': summary.get('market_focus', 'Unknown'),
        'service_tier': summary.get('service_tier', 'Unknown'),
        'company_size': summary.get('company_size', 'Unknown'),
        'typical_project_size': summary.get('typical_project_size', ''),
        'years_in_business': summary.get('years_in_business', ''),
        'specializations': summary.get('specializations', []),
    }


# ============================================================================
# Session State
# ============================================================================

if 'current_index' not in st.session_state:
    st.session_state.current_index = 0


# ============================================================================
# Main Application
# ============================================================================

def main():
    # Load data
    df = load_data()
    
    if df.empty:
        st.error("No insights available. Run the insight generation script first.")
        st.code("python scripts/generate_insights.py --regenerate")
        return
    
    # ========== SIDEBAR: Contractor List ==========
    with st.sidebar:
        st.markdown("### 📋 Contractors")
        
        # Search filter
        search = st.text_input("🔍 Search", placeholder="Type to filter...", key="search")
        
        # Tier filter
        tier_filter = st.selectbox(
            "Filter by Tier",
            ["All", "Tier 1", "Tier 2", "Tier 3"],
            key="tier_filter"
        )
        
        st.divider()
        
        # Apply filters
        filtered_df = df.copy()
        
        if search:
            filtered_df = filtered_df[
                filtered_df['company_name'].str.contains(search, case=False, na=False)
            ]
        
        if tier_filter != "All":
            filtered_df = filtered_df[
                filtered_df['insight'].apply(lambda x: tier_filter in x.get('buying_power_tier', ''))
            ]
        
        filtered_df = filtered_df.reset_index(drop=True)
        
        if filtered_df.empty:
            st.warning("No contractors match filters.")
            return
        
        # Reset index if out of bounds
        if st.session_state.current_index >= len(filtered_df):
            st.session_state.current_index = 0
        
        st.caption(f"{len(filtered_df)} contractors")
        
        # Contractor cards
        for idx, row in filtered_df.iterrows():
            is_active = idx == st.session_state.current_index
            
            location = f"{row['city']}, {row['state']}" if pd.notna(row['city']) else "Unknown"
            rating = f"⭐ {row['rating']:.1f}" if pd.notna(row['rating']) else ""
            
            # Use a button styled as a card
            button_type = "primary" if is_active else "secondary"
            
            col1, col2 = st.columns([4, 1])
            with col1:
                if st.button(
                    f"**{row['company_name']}**\n\n{location} {rating}",
                    key=f"card_{idx}",
                    use_container_width=True,
                    type=button_type
                ):
                    st.session_state.current_index = idx
                    st.rerun()
    
    # ========== MAIN CONTENT ==========
    row = filtered_df.iloc[st.session_state.current_index]
    insight = row['insight']
    enrichment = row['enrichment']
    tags = get_enrichment_tags(enrichment)
    
    # ----- HEADER -----
    st.title(f"🎯 {row['company_name']}")
    
    # Tier badge
    tier_text = insight.get('buying_power_tier', 'Unknown')
    if "Tier 1" in tier_text:
        tier_emoji = "🥇"
    elif "Tier 2" in tier_text:
        tier_emoji = "🥈"
    else:
        tier_emoji = "🥉"
    
    # ----- QUICK INFO ROW -----
    col1, col2, col3, col4 = st.columns(4)
    
    with col1:
        location = f"{row['city']}, {row['state']}" if pd.notna(row['city']) else "Unknown"
        st.metric("📍 Location", location)
    
    with col2:
        rating = f"{row['rating']:.1f} ⭐" if pd.notna(row['rating']) else "N/A"
        st.metric("Rating", rating)
    
    with col3:
        cert = row['certification_level'] if pd.notna(row['certification_level']) else "None"
        st.metric("🏆 Certification", cert)
    
    with col4:
        st.metric("Tier", f"{tier_emoji} {tier_text.split('(')[0].strip()}")
    
    # ----- PHONE -----
    phone = row['phone'] if pd.notna(row['phone']) else "No phone"
    st.info(f"📞 **Call:** {phone}")
    
    st.divider()
    
    # ========== ABOUT SECTION ==========
    st.subheader("📖 About This Company")
    
    about_text = insight.get('about_summary', 'No summary available.')
    st.write(about_text)
    
    # Tags row
    tag_col1, tag_col2, tag_col3 = st.columns(3)
    
    with tag_col1:
        st.caption("Market Focus")
        st.markdown(f"**{tags['market_focus']}**")
    
    with tag_col2:
        st.caption("Service Tier")
        st.markdown(f"**{tags['service_tier']}**")
    
    with tag_col3:
        st.caption("Company Size")
        st.markdown(f"**{tags['company_size']}**")
    
    # Additional context
    extra_info = []
    if tags['years_in_business']:
        extra_info.append(f"🗓️ {tags['years_in_business']} years in business")
    if tags['typical_project_size']:
        extra_info.append(f"💰 Typical projects: {tags['typical_project_size']}")
    
    if extra_info:
        st.caption(" • ".join(extra_info))
    
    st.divider()
    
    # ========== KEY TALKING POINTS ==========
    st.subheader("📋 Key Talking Points")
    
    pitch_points = insight.get('pitch_points', [])
    if pitch_points:
        for i, point in enumerate(pitch_points, 1):
            st.markdown(f"**{i}.** {point}")
    else:
        st.write("No pitch points available.")
    
    st.divider()
    
    # ========== OPENING LINE ==========
    st.subheader("💬 Opening Line")
    
    icebreaker = insight.get('icebreaker', 'No icebreaker available')
    st.success(f'"{icebreaker}"')
    
    st.divider()
    
    # ========== EMAIL (HIDDEN) ==========
    with st.expander("✉️ View Email Draft"):
        email_text = insight.get('email_draft', 'No email draft available')
        st.code(email_text, language=None)
    
    # ========== WEBSITE LINK ==========
    if pd.notna(row['website']):
        st.link_button("🌐 Visit Website", row['website'])
    
    # ========== NAVIGATION AT BOTTOM ==========
    st.divider()
    
    nav_col1, nav_col2, nav_col3 = st.columns([1, 2, 1])
    
    with nav_col1:
        if st.button("⬅️ Previous", use_container_width=True, 
                     disabled=st.session_state.current_index == 0):
            st.session_state.current_index -= 1
            st.rerun()
    
    with nav_col2:
        st.markdown(
            f"<p style='text-align: center; color: #666;'>Lead {st.session_state.current_index + 1} of {len(filtered_df)}</p>",
            unsafe_allow_html=True
        )
    
    with nav_col3:
        if st.button("Next ➡️", use_container_width=True,
                     disabled=st.session_state.current_index >= len(filtered_df) - 1):
            st.session_state.current_index += 1
            st.rerun()


if __name__ == "__main__":
    main()
