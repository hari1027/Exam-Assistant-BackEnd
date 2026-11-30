"""File storage for uploaded PDFs: a local folder in development, Supabase
Storage in production (when SUPABASE_URL and SUPABASE_SERVICE_KEY are set).

Files are never served directly to browsers; the backend reads them after a
permission check.
"""

from pathlib import Path

import httpx

from app.core.config import settings


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root not in path.parents:  # no "../" tricks
            raise ValueError("Invalid storage key")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> None:
        import shutil

        shutil.rmtree(self._path(prefix), ignore_errors=True)


class SupabaseStorage:
    """Supabase Storage over its REST API, using the service key (backend only)."""

    def __init__(self, url: str, service_key: str, bucket: str):
        self.base = f"{url.rstrip('/')}/storage/v1/object/{bucket}"
        # New Supabase secret keys (sb_secret_...) go in the apikey header only;
        # the old JWT service_role keys also need the Authorization header.
        self.headers = {"apikey": service_key}
        if not service_key.startswith("sb_"):
            self.headers["Authorization"] = f"Bearer {service_key}"

    def put(self, key: str, data: bytes, content_type: str) -> None:
        response = httpx.post(
            f"{self.base}/{key}",
            content=data,
            timeout=120,
            headers={**self.headers, "Content-Type": content_type, "x-upsert": "true"},
        )
        response.raise_for_status()

    def get(self, key: str) -> bytes:
        response = httpx.get(f"{self.base}/{key}", headers=self.headers, timeout=120)
        response.raise_for_status()
        return response.content

    def delete(self, key: str) -> None:
        httpx.delete(f"{self.base}/{key}", headers=self.headers, timeout=30)

    def delete_prefix(self, prefix: str) -> None:
        """Deletes every file under a folder (Supabase lists then deletes in bulk)."""
        root, bucket = self.base.rsplit("/object/", 1)
        listing = httpx.post(
            f"{root}/object/list/{bucket}",
            headers=self.headers,
            timeout=30,
            json={"prefix": prefix, "limit": 1000},
        )
        if listing.status_code != 200:
            return
        names = [f"{prefix.rstrip('/')}/{item['name']}" for item in listing.json()]
        if names:
            httpx.request(
                "DELETE",
                f"{root}/object/{bucket}",
                headers=self.headers,
                json={"prefixes": names},
                timeout=30,
            )


def get_storage() -> LocalStorage | SupabaseStorage:
    if settings.supabase_url and settings.supabase_service_key:
        return SupabaseStorage(
            settings.supabase_url, settings.supabase_service_key, settings.storage_bucket
        )
    return LocalStorage(settings.storage_dir)
