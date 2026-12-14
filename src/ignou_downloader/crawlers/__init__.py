"""Crawler implementations for IGNOU eGyanKosh and generic websites/directories."""

from .base import (
    HttpClient,
    detect_language,
    detect_site_mode,
    infer_source_label,
    is_egyankosh_url,
    is_hindi_text,
    is_valid_http_url,
    normalize_url,
    safe_name,
)
from .egyankosh import (
    crawl_egyankosh,
    filter_download_candidates,
    filter_language_candidates,
    inspect_egyankosh_url,
)
from .generic import crawl_generic

__all__ = [
    "HttpClient",
    "crawl_egyankosh",
    "crawl_generic",
    "detect_language",
    "detect_site_mode",
    "filter_download_candidates",
    "filter_language_candidates",
    "infer_source_label",
    "is_egyankosh_url",
    "is_hindi_text",
    "is_valid_http_url",
    "normalize_url",
    "safe_name",
]
