"""Cliente asíncrono para la API de Tavily (búsqueda profunda y extracción limpia).

Usado por el modo `/agent` exclusivo para usuarios [PREMIUM].
"""

import httpx

from .web import Source, validate_url

BASE_URL = "https://api.tavily.com"
TIMEOUT = httpx.Timeout(45, connect=10)


class TavilyError(Exception):
    """Error controlado al consultar la API de Tavily."""


class Tavily:
    def __init__(self, key: str = ""):
        self.key = (key or "").strip()
        self.client = httpx.AsyncClient(
            timeout=TIMEOUT,
            trust_env=False,
            headers={"User-Agent": "NullRouter/2.2 (+tavily-agent)"},
        )

    @property
    def available(self) -> bool:
        return bool(self.key)

    async def close(self):
        await self.client.aclose()

    async def search(
        self,
        query: str,
        *,
        depth: str = "advanced",
        max_results: int = 6,
        topic: str = "general",
        time_range: str | None = None,
        include_images: bool = False,
    ) -> tuple[list[Source], list[str]]:
        """Ejecuta POST /search en Tavily y devuelve (fuentes, urls_de_imagenes)."""
        if not self.key:
            raise TavilyError("Falta la clave de Tavily.")
        q = " ".join(str(query or "").split())[:500]
        if not q:
            raise TavilyError("La consulta para Tavily está vacía.")
        payload = {
            "query": q,
            "search_depth": "advanced" if depth == "advanced" else "basic",
            "max_results": max(1, min(int(max_results or 6), 10)),
            "topic": "news" if topic == "news" else "general",
            "include_answer": False,
            "include_images": bool(include_images),
        }
        if time_range in ("day", "week", "month", "year"):
            payload["time_range"] = time_range
        try:
            r = await self.client.post(
                f"{BASE_URL}/search",
                headers={"Authorization": f"Bearer {self.key}"},
                json=payload,
            )
        except httpx.HTTPError:
            raise TavilyError("Tavily no respondió a tiempo.") from None
        if r.status_code in (401, 403):
            raise TavilyError("Clave de Tavily no válida o sin permiso.")
        if r.status_code == 429:
            raise TavilyError("Límite de peticiones de Tavily alcanzado.")
        if r.status_code != 200:
            raise TavilyError(f"Tavily devolvió HTTP {r.status_code}.")
        try:
            data = r.json()
        except ValueError:
            raise TavilyError("Tavily devolvió una respuesta ilegible.") from None

        sources: list[Source] = []
        for item in data.get("results") or []:
            raw_url = item.get("url") or ""
            try:
                url = validate_url(raw_url)
            except ValueError:
                continue
            title = str(item.get("title") or "Fuente Tavily")[:200]
            content = str(item.get("content") or "").strip()[:3000]
            if not content:
                continue
            sources.append(Source(len(sources) + 1, title, url, content, True))

        images: list[str] = []
        for img in data.get("images") or []:
            raw_img = img.get("url") if isinstance(img, dict) else str(img or "")
            try:
                images.append(validate_url(raw_img))
            except ValueError:
                continue
        return sources, images[:4]

    async def extract(self, urls: list[str]) -> list[Source]:
        """Extrae contenido limpio de hasta 4 URLs mediante POST /extract."""
        if not self.key:
            raise TavilyError("Falta la clave de Tavily.")
        clean_urls = []
        for raw in (urls or [])[:4]:
            try:
                clean_urls.append(validate_url(str(raw).strip()))
            except ValueError:
                continue
        if not clean_urls:
            raise TavilyError("No hay URLs válidas para extraer.")
        try:
            r = await self.client.post(
                f"{BASE_URL}/extract",
                headers={"Authorization": f"Bearer {self.key}"},
                json={"urls": clean_urls},
            )
        except httpx.HTTPError:
            raise TavilyError("Tavily Extract no respondió.") from None
        if r.status_code in (401, 403):
            raise TavilyError("Clave de Tavily no válida.")
        if r.status_code == 429:
            raise TavilyError("Límite de Tavily Extract alcanzado.")
        if r.status_code != 200:
            raise TavilyError(f"Tavily Extract devolvió HTTP {r.status_code}.")
        try:
            data = r.json()
        except ValueError:
            raise TavilyError("Respuesta ilegible de Tavily Extract.") from None

        sources: list[Source] = []
        for item in data.get("results") or []:
            raw_url = item.get("url") or ""
            try:
                url = validate_url(raw_url)
            except ValueError:
                continue
            content = str(item.get("raw_content") or item.get("content") or "").strip()[:4500]
            if not content:
                continue
            host = httpx.URL(url).host or "web"
            sources.append(Source(len(sources) + 1, f"Extracto de {host}", url, content, True))
        return sources


__all__ = ["Tavily", "TavilyError"]
