"""Storage backends for persisting scraped products. Use SupabaseStorageProvider."""

from .base import StorageProvider
from .supabase_provider import SupabaseStorageProvider

__all__ = [
    "StorageProvider",
    "SupabaseStorageProvider",
]
