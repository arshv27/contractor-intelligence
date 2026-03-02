# Contractor Intelligence Platform

**An AI-powered sales intelligence system for roofing contractors**

Built with Playwright, Perplexity AI, GPT-4o, and Streamlit.

## Demo Data

This repository includes a pre-populated SQLite database (`data/contractors.db`) with **enriched contractor records and AI-generated sales insights**, so you can explore the dashboards immediately without running the scraper or enrichment pipeline.

```bash
# Quick start
pip install -r requirements.txt
streamlit run dashboard.py
```

## Features

- **Stealth Web Scraping** — Playwright-based extraction that bypasses Akamai Bot Manager
- **Hybrid Enrichment** — Perplexity AI + Tavily fallback for owner names, BBB ratings, and reviews
- **AI Sales Insights** — GPT-4o generates tiered strategies, talking points, and email drafts
- **Dual Dashboards** — Admin view for data management + Sales rep view optimized for live calls

## Architecture

The platform consists of four decoupled modules:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         GAF Contractor Intelligence                         │
└─────────────────────────────────────────────────────────────────────────────┘
                                      │
         ┌────────────────────────────┼────────────────────────────┐
         ▼                            ▼                            ▼
┌─────────────────┐        ┌─────────────────┐        ┌─────────────────────┐
│  STEALTH        │        │   AGENTIC       │        │   AI INSIGHTS       │
│  SCRAPER        │───────▶│   ENRICHMENT    │───────▶│   ENGINE            │
│                 │        │                 │        │                     │
│  Playwright     │        │  Perplexity AI  │        │  GPT-4o             │
│  + Anti-bot     │        │  + Tavily       │        │  + Pydantic         │
│  bypass         │        │  fallback       │        │  validation         │
└─────────────────┘        └─────────────────┘        └─────────────────────┘
         │                            │                            │
         └────────────────────────────┼────────────────────────────┘
                                      ▼
                        ┌─────────────────────────┐
                        │   SQLite + JSON Hybrid  │
                        │   (Structured + Flex)   │
                        └─────────────────────────┘
                                      │
                   ┌──────────────────┴──────────────────┐
                   ▼                                     ▼
          ┌─────────────────┐                  ┌─────────────────┐
          │  Admin Dashboard │                  │  Sales Dashboard │
          │  (app.py)        │                  │  (dashboard.py)  │
          │                  │                  │                  │
          │  • Scrape control│                  │  • Single-lead   │
          │  • Data explorer │                  │  • Talking points│
          │  • Export tools  │                  │  • Icebreakers   │
          └─────────────────┘                  └─────────────────┘
```

**Data Flow:**
1. **Scrape** → Extract contractor data from GAF.com (bypasses Akamai)
2. **Enrich** → Add owner names, BBB ratings, Google reviews via LLM search
3. **Analyze** → Generate sales tiers, pitch points, personalized emails
4. **Serve** → Instant dashboard loads via pre-computed insights

## Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| **Playwright (Headed)** over HTTP requests | GAF.com uses Akamai Bot Manager; headless browsers are fingerprinted |
| **Perplexity AI** over raw web scraping | LLM-driven search returns structured JSON; 90%+ review extraction accuracy |
| **Pre-computed insights** over on-the-fly | LLM calls take 5-10s; sales reps need sub-100ms page loads |
| **Hybrid SQL + JSON schema** | Fast filtering on indexed columns + flexible storage for variable enrichment data |

See [Technical Report](docs/TECHNICAL_REPORT.md) for detailed rationale and challenges.

## Quick Start

### Prerequisites

- Python 3.11+
- API keys for OpenAI, Perplexity, and optionally Tavily

### Installation

```bash
# Clone the repository
git clone https://github.com/yourusername/contractor-intelligence.git
cd contractor-intelligence

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Install Playwright browsers (only needed for scraping)
playwright install chromium
```

### Configuration

```bash
# Copy the environment template
cp .env.example .env

# Edit .env with your API keys
```

### Running the Dashboards

```bash
# Sales rep dashboard (recommended - single-lead view with AI insights)
streamlit run dashboard.py

# Admin dashboard (scraping controls, data exploration, exports)
streamlit run app.py
```

### Running the Pipeline (Optional)

The database already includes demo data. To refresh or extend:

```bash
# 1. Scrape contractors for a ZIP code
python -m src.scraper_stealth 10013

# 2. Enrich contractor records
python enrich_contractors.py

# 3. Generate AI sales insights
python scripts/generate_insights.py --regenerate
```

## Project Structure

```
├── app.py                    # Admin dashboard (scraping, data management)
├── dashboard.py              # Sales rep dashboard (single-lead view)
├── enrich_contractors.py     # Enrichment worker (Perplexity + Tavily)
├── src/
│   ├── config.py             # Pydantic settings
│   ├── database.py           # Async SQLAlchemy layer
│   ├── models.py             # ORM + Pydantic models
│   ├── scraper.py            # Basic Playwright scraper
│   └── scraper_stealth.py    # Anti-bot bypass scraper
├── scripts/
│   └── generate_insights.py  # GPT-4o insights batch job
├── data/
│   └── contractors.db        # SQLite database (included for demo)
├── docs/
│   ├── TECHNICAL_REPORT.md   # Architecture and design decisions
│   ├── LOCAL_SETUP.md        # Detailed setup instructions
│   └── IMPROVEMENTS.md       # Future roadmap
└── requirements.txt
```

## Documentation

| Document | Description |
|----------|-------------|
| [Technical Report](docs/TECHNICAL_REPORT.md) | Architecture, design decisions, challenges |
| [Local Setup](docs/LOCAL_SETUP.md) | Detailed installation and configuration guide |
| [Future Improvements](docs/IMPROVEMENTS.md) | Ideas for enhancing the platform |

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.

## Author

[**Arsh Verma**](https://arshv27.github.io)
