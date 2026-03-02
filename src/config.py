"""
Configuration module for the GAF Contractor Scraper.

Centralizes all settings and environment variables.
"""

import os
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List, Optional


# Database path constant for sync access (dashboard, scripts)
DB_PATH = Path(__file__).parent.parent / "data" / "contractors.db"


class Settings(BaseSettings):
    """
    Application settings with environment variable support.
    
    Attributes:
        database_url: SQLite database connection string.
        gaf_base_url: Base URL for GAF contractor search.
        default_zip_codes: List of zip codes to scrape by default.
        scrape_delay_seconds: Delay between page loads (politeness).
        max_concurrent_browsers: Maximum parallel browser instances.
        headless: Whether to run browser in headless mode.
    """
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # Allow extra env vars like API keys
    )
    
    # Database
    database_url: str = "sqlite+aiosqlite:///./data/contractors.db"
    
    # GAF Website
    gaf_base_url: str = "https://www.gaf.com/en-us/roofing-contractors/residential"
    default_distance: int = 25
    default_zip_codes: List[str] = ["10013"]
    
    # Scraper Settings
    scrape_delay_seconds: float = 2.0
    max_concurrent_browsers: int = 3
    headless: bool = True
    request_timeout_ms: int = 60000
    
    # API Keys (loaded from .env)
    tavily_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None
    perplexity_api_key: Optional[str] = None
    
    # User Agents for rotation
    user_agents: List[str] = [
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]


# Singleton settings instance
settings = Settings()

# Ensure data directory exists
DATA_DIR = Path("./data")
DATA_DIR.mkdir(exist_ok=True)
