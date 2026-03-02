# Future Improvements

This document outlines potential enhancements to the Contractor Intelligence Platform.

## High Priority

### 1. Data Freshness Lifecycle

**Current State:** Records are scraped once and may become stale.

**Improvement:** Implement a "Time-To-Live" (TTL) policy where records older than 30 days are automatically reset to `PENDING` status for re-verification.

**Implementation:**
```python
# Scheduled job to mark stale records
UPDATE contractors 
SET enrichment_status = 'PENDING'
WHERE updated_at < NOW() - INTERVAL '30 days'
  AND enrichment_status = 'COMPLETED';
```

### 2. Headless Scraping

**Current State:** Scraper requires headed browser mode to bypass Akamai.

**Improvement:** Investigate advanced evasion techniques:
- Residential proxy rotation (Bright Data, Oxylabs)
- Browser fingerprinting tools (`nodriver`, `undetected-chromedriver`)
- Playwright's built-in stealth improvements

**Impact:** Enable server-side scraping without GUI requirements.

### 3. Lead Scoring Model

**Current State:** Rule-based "Tier" logic (Master Elite → Tier 1, etc.).

**Improvement:** Replace with ML model trained on:
- Review sentiment scores
- BBB rating + accreditation
- Years in business
- Response rate metrics (if available)
- Historical conversion data (if integrated with CRM)

**Expected Output:** Numeric score (0-100) with explainability.

---

## Medium Priority

### 4. CRM Integration

**Current State:** Data stays in local SQLite; sales reps copy manually.

**Improvement:** Push insights directly to CRM:
- **HubSpot:** Use Contacts API to create/update records
- **Salesforce:** Use REST API for Lead objects
- **Sync fields:** Tier, talking points, email draft

**Implementation:**
```python
async def sync_to_hubspot(contractor_id: int):
    insight = await get_insight(contractor_id)
    hubspot_client.crm.contacts.basic_api.create(
        properties={
            "company": insight.company_name,
            "custom_tier": insight.buying_power_tier,
            "custom_icebreaker": insight.icebreaker,
        }
    )
```

### 5. Real-Time Webhooks

**Current State:** Re-enrichment is manual.

**Improvement:** Trigger re-enrichment automatically when:
- Google Maps rating changes
- New reviews appear
- BBB status updates

**Architecture:**
- Monitor contractor profiles via scheduled checks or third-party notification services
- Push change events to webhook endpoint
- Webhook triggers targeted re-enrichment

### 6. Review Sentiment Analysis

**Current State:** Basic sentiment summary from Perplexity.

**Improvement:** Structured sentiment analysis:
- Extract individual review topics (quality, timeliness, communication, price)
- Generate per-topic scores
- Identify common praise/complaint patterns

**Implementation:**
```python
class ReviewSentiment(BaseModel):
    quality_score: float      # 0-1
    timeliness_score: float   # 0-1
    communication_score: float # 0-1
    price_perception: str     # "budget", "fair", "premium"
    top_praise: list[str]
    top_complaints: list[str]
```

---

## Lower Priority

### 7. Multi-Tenant Support

**Current State:** Single-user SQLite database.

**Improvement:** Multi-tenant architecture:
- PostgreSQL with row-level security
- Organization-scoped API keys
- Per-tenant data isolation

### 8. Competitor Analysis

**Current State:** Each contractor analyzed in isolation.

**Improvement:** Cross-reference contractors in the same service area:
- Identify market positioning gaps
- Highlight differentiators for sales pitches
- Show local market share estimates

### 9. Async Streaming Insights

**Current State:** Insights are batch-generated and stored.

**Improvement:** Stream insights generation for real-time UX:
- Use OpenAI streaming API
- Display progressive generation in dashboard
- Allow user to refine/regenerate on the fly

### 10. Export Templates

**Current State:** CSV/JSON export of raw data.

**Improvement:** Templated exports:
- PDF one-pagers for each contractor
- PowerPoint slides for team meetings
- Formatted email sequences for outreach

---

## Technical Debt

### Items to Address

| Item | Impact | Effort |
|------|--------|--------|
| Unify DB access (remove sync sqlite3 in dashboard.py) | Low | Low |
| Add comprehensive test suite | Medium | Medium |
| Dockerize application | Medium | Low |
| Add logging framework (structlog) | Low | Low |
| Implement rate limiting for API calls | Medium | Low |
| Add health check endpoints | Low | Low |

### Dashboard Code Improvements

1. **Unify database access:** `dashboard.py` uses sync `sqlite3` while rest uses async SQLAlchemy
2. **Centralize config:** Remove hardcoded `"data/contractors.db"` paths
3. **Add error boundaries:** Graceful degradation if insights are missing
