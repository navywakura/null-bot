"""Deep web search through the Onion Search Engine API (free plan)."""

import time

import httpx

API = "https://onionsearchengine.com/api.php"
MONTH_LIMIT = 1000
PER_USER = 3
WINDOW_HOURS = 12


class DeepError(Exception):
    pass


async def search(client, query, *, key, page=1, limit=8):
    if not key:
        raise DeepError("Búsqueda en la deep web desactivada: falta la clave.")
    try:
        r = await client.get(
            API,
            params={"q": query, "page": page},
            headers={"X-API-Key": key, "User-Agent": "exp-discord-bot/0.1"},
        )
    except httpx.HTTPError:
        raise DeepError("La API de la deep web no responde.") from None
    if r.status_code == 429:
        raise DeepError("La API de la deep web está limitando peticiones; prueba más tarde.")
    if r.status_code != 200:
        raise DeepError(f"La API de la deep web devolvió {r.status_code}.")
    try:
        payload = r.json()
    except ValueError:
        raise DeepError("Respuesta inválida de la API de la deep web.") from None
    if payload.get("status") != "success":
        raise DeepError("La API de la deep web rechazó la búsqueda.")
    items = [i for i in (payload.get("results") or []) if str(i.get("url") or "").startswith("http")]
    # The ObjectId prefix is the indexing timestamp: newest first, drop stale onions.
    items.sort(key=_indexed, reverse=True)
    fresh = [i for i in items if time.time() - _indexed(i) < 730 * 86400]
    if len(fresh) >= 3:
        items = fresh
    results = []
    for item in items[:limit]:
        ts = _indexed(item)
        results.append(
            {
                "title": " ".join(str(item.get("title") or "Sin título").split())[:160],
                "url": str(item["url"])[:300],
                "context": " ".join(str(item.get("context") or "").split())[:240],
                "date": time.strftime("%Y-%m", time.gmtime(ts)) if ts else "?",
            }
        )
    return results


def _indexed(item):
    oid = str((item.get("_id") or {}).get("$oid") or "")
    try:
        return int(oid[:8], 16)
    except ValueError:
        return 0


def tool_text(results):
    if not results:
        return "Sin resultados en la deep web."
    return "\n".join(
        f"{i}. {r['title']} [{r.get('date', '?')}]\n{r['url']}\n{r['context']}"
        for i, r in enumerate(results, 1)
    )
