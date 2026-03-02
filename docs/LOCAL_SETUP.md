# Local Setup Guide

This guide walks you through setting up the Contractor Intelligence Platform on your local machine.

## Prerequisites

- Python 3.11 or higher
- pip (Python package manager)
- API keys for:
  - **OpenAI** (required for insights generation)
  - **Perplexity** (required for enrichment)
  - **Tavily** (optional, fallback for enrichment)

## Installation

### 1. Clone the Repository

```bash
git clone https://github.com/yourusername/contractor-intelligence.git
cd contractor-intelligence
```

### 2. Create Virtual Environment

```bash
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Install Playwright Browsers (Optional - for scraping)

Only needed if you plan to run the scraper:

```bash
playwright install chromium
```

### 5. Configure Environment Variables

```bash
# Copy the template
cp .env.example .env

# Edit with your API keys
nano .env  # or use your preferred editor
```

Required variables:
```
OPENAI_API_KEY=sk-...
PERPLEXITY_API_KEY=pplx-...
TAVILY_API_KEY=tvly-...  # Optional
```

## Running the Application

### Sales Rep Dashboard (Recommended)

The primary interface for sales representatives. Shows pre-computed AI insights, talking points, and email drafts.

```bash
streamlit run dashboard.py
```

Open http://localhost:8501 in your browser.

### Admin Dashboard

For data management, scraping controls, and enrichment monitoring.

```bash
streamlit run app.py
```

## Running the Pipeline (Optional)

The repository includes a pre-populated database for demo purposes. If you want to scrape fresh data:

### Step 1: Scrape Contractors

```bash
# Scrape contractors for a specific ZIP code
python -m src.scraper_stealth 10013

# Scrape multiple ZIP codes
python -m src.scraper_stealth 10013 10001 10012
```

**Note:** Scraping requires a visible browser window (`headless=False`) to bypass Akamai detection.

### Step 2: Enrich Contractor Data

```bash
# Run enrichment for all PENDING contractors
python enrich_contractors.py

# Run with continuous mode (keeps processing)
python enrich_contractors.py --workers 1 --continuous

# View enrichment statistics
python enrich_contractors.py --stats
```

### Step 3: Generate AI Insights

```bash
# Generate insights for all enriched contractors
python scripts/generate_insights.py

# Regenerate all insights (overwrites existing)
python scripts/generate_insights.py --regenerate
```

## Database

The application uses SQLite by default. The database file is located at `data/contractors.db`.

### Schema Overview

- **contractors**: Core contractor data + enrichment
- **insights**: Pre-computed AI sales strategies

### Viewing the Database

```bash
sqlite3 data/contractors.db

# List tables
.tables

# View schema
.schema contractors

# Query data
SELECT company_name, city, state, enrichment_status FROM contractors LIMIT 5;
```

## Troubleshooting

### Scraper Getting Blocked

If the scraper is being detected:
1. Ensure you're running in headed mode (`headless=False`)
2. Try increasing delays in `src/config.py`
3. Clear browser state and cookies

### Enrichment Failing

1. Check your API keys in `.env`
2. Verify you have API credits remaining
3. Check the `enrichment_notes` field for error messages

### Dashboard Not Loading

1. Ensure the database exists at `data/contractors.db`
2. Run `python -m src.seed_data` to create demo data if needed
3. Check for Python/Streamlit errors in the terminal

## Development

### Code Style

The project uses:
- Type hints (Python 3.11+)
- Pydantic v2 for data validation
- Async/await for I/O operations
- SQLAlchemy 2.0 for database access

### Project Structure

```
├── app.py                    # Admin dashboard
├── dashboard.py              # Sales rep dashboard
├── enrich_contractors.py     # Enrichment worker
├── src/
│   ├── config.py             # Pydantic settings
│   ├── database.py           # Async SQLAlchemy
│   ├── models.py             # ORM + Pydantic models
│   ├── scraper.py            # Basic scraper
│   └── scraper_stealth.py    # Stealth scraper
├── scripts/
│   └── generate_insights.py  # AI insights batch job
└── data/
    └── contractors.db        # SQLite database
```
