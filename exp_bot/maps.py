"""Geocodificación y mapas PNG con pin para `/ask`, menciones y `/agent`.

Orden de geocodificación:
1. InkaMaps (`api.inkamaps.com/v1/geocode`) — SOLO si se detecta una dirección de Perú.
2. Geoapify (`api.geoapify.com/v1/geocode/search`) — cobertura mundial.
3. Nominatim (`nominatim.openstreetmap.org/search`) — respaldo gratuito sin clave.

Renderizado del mapa PNG con pin:
1. Librería `staticmap` (tiles OSM + pin dibujado sobre el punto exacto).
2. Respaldo con Geoapify Static Maps API (`maps.geoapify.com/v1/staticmap`).

Disponible para todos los usuarios (`[FREEMIUM]` y `[PREMIUM]`).
"""

import asyncio
import io
import re
import unicodedata
from dataclasses import dataclass

import httpx
from PIL import Image, ImageDraw, ImageFont

from .web import Source

UA = "NullRouter/2.2 (+maps)"
TIMEOUT = httpx.Timeout(15, connect=8)

INKA_GEOCODE_URL = "https://api.inkamaps.com/v1/geocode"
INKA_PLACES_URL = "https://api.inkamaps.com/v1/places/textsearch"
GEOAPIFY_GEOCODE_URL = "https://api.geoapify.com/v1/geocode/search"
GEOAPIFY_PLACES_URL = "https://api.geoapify.com/v2/places"
GEOAPIFY_STATIC_URL = "https://maps.geoapify.com/v1/staticmap"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

# Palabras clave geográficas inequívocas de Perú (normalizadas sin tildes).
PERU_MARKERS = (
    "peru",
    "lima",
    "callao",
    "miraflores",
    "san isidro",
    "barranco",
    "surco",
    "santiago de surco",
    "san borja",
    "jesus maria",
    "lince",
    "pueblo libre",
    "magdalena del mar",
    "san miguel",
    "los olivos",
    "chorrillos",
    "la molina",
    "la victoria",
    "rimac",
    "brena",
    "san juan de lurigancho",
    "san juan de miraflores",
    "villa el salvador",
    "villa maria del triunfo",
    "ate vitarte",
    "arequipa",
    "cusco",
    "cuzco",
    "trujillo",
    "chiclayo",
    "piura",
    "iquitos",
    "huancayo",
    "tacna",
    "puno",
    "ica",
    "chimbote",
    "cajamarca",
    "pucallpa",
    "ayacucho",
    "huanuco",
    "tarapoto",
    "tumbes",
    "moquegua",
    "juliaca",
    "sullana",
    "huaraz",
    "machu picchu",
    "huancavelica",
    "apurimac",
    "abancay",
    "moyobamba",
    "chachapoyas",
    "puerto maldonado",
    "cerro de pasco",
    "jiron",
    "jr.",
    "aa.hh",
)

# Países distintos a Perú que evitan falsos positivos (p. ej. "Lima, Ohio" o "Trujillo, España").
NON_PERU_COUNTRIES = (
    "espana",
    "spain",
    "mexico",
    "argentina",
    "chile",
    "colombia",
    "ecuador",
    "bolivia",
    "venezuela",
    "uruguay",
    "paraguay",
    "brasil",
    "brazil",
    "estados unidos",
    "usa",
    "ohio",
    "california",
    "texas",
    "florida",
    "francia",
    "france",
    "italia",
    "italy",
    "alemania",
    "germany",
    "reino unido",
    "uk",
    "portugal",
    "japon",
    "japan",
    "canada",
    "caceres",
    "extremadura",
)


class MapError(Exception):
    """Error controlado al geocodificar o renderizar un mapa."""


@dataclass(frozen=True)
class Place:
    label: str
    lat: float
    lon: float
    provider: str
    url: str
    details: str = ""


def _fold(text: str) -> str:
    norm = unicodedata.normalize("NFD", str(text or "").casefold())
    return "".join(c for c in norm if unicodedata.category(c) != "Mn")


def is_peru_address(query: str) -> bool:
    """Devuelve True solo si la dirección/consulta apunta a Perú."""
    folded = _fold(query)
    if not folded.strip():
        return False
    # Si menciona explícitamente "peru", siempre es Perú.
    if re.search(r"\bperu\b", folded):
        return True
    # Si menciona otro país/estado extranjero, NO usar InkaMaps (ej. "Lima, Ohio" o "Trujillo, España").
    for other in NON_PERU_COUNTRIES:
        if re.search(rf"\b{re.escape(other)}\b", folded):
            return False
    for marker in PERU_MARKERS:
        if "." in marker:
            if marker in folded:
                return True
        elif re.search(rf"\b{re.escape(marker)}\b", folded):
            return True
    return False


def _osm_url(lat: float, lon: float, zoom: int = 16) -> str:
    return f"https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map={zoom}/{lat:.6f}/{lon:.6f}"


async def _geocode_inkamaps(query: str, key: str, client: httpx.AsyncClient) -> Place | None:
    if not key:
        return None
    headers = {"x-api-key": key, "Accept": "application/json", "User-Agent": UA}
    try:
        r = await client.get(INKA_GEOCODE_URL, params={"address": query}, headers=headers)
        if r.status_code == 200:
            data = r.json() or {}
            results = data.get("results") or []
            if results:
                first = results[0]
                coords = (first.get("geometry") or {}).get("coordinates") or {}
                lat, lon = coords.get("lat"), coords.get("lon")
                if lat is not None and lon is not None:
                    lat_f, lon_f = float(lat), float(lon)
                    label = (
                        first.get("standard_address")
                        or first.get("short_address")
                        or query
                    )
                    postal = first.get("postal_code") or ""
                    conf = first.get("confidence")
                    bits = []
                    if postal:
                        bits.append(f"CP {postal}")
                    if conf is not None:
                        bits.append(f"confianza {float(conf):.0%}")
                    return Place(
                        label=str(label)[:220],
                        lat=lat_f,
                        lon=lon_f,
                        provider="InkaMaps",
                        url=_osm_url(lat_f, lon_f),
                        details=" · ".join(bits),
                    )
    except Exception:
        pass

    # Respaldo InkaMaps Places Text Search para puntos de interés en Perú.
    try:
        r2 = await client.get(INKA_PLACES_URL, params={"query": query}, headers=headers)
        if r2.status_code == 200:
            results = (((r2.json() or {}).get("data") or {}).get("results")) or []
            if results:
                first = results[0]
                loc = first.get("location") or {}
                lat, lon = loc.get("lat"), loc.get("lon")
                if lat is not None and lon is not None:
                    lat_f, lon_f = float(lat), float(lon)
                    name = str(first.get("name") or query).strip()
                    city = str(first.get("city") or "").strip()
                    label = f"{name.title()}, {city.title()}, Perú" if city else name.title()
                    cat = str(first.get("categoria") or first.get("rubro") or "").strip()
                    return Place(
                        label=label[:220],
                        lat=lat_f,
                        lon=lon_f,
                        provider="InkaMaps",
                        url=_osm_url(lat_f, lon_f),
                        details=cat,
                    )
    except Exception:
        pass
    return None


async def _geocode_geoapify(query: str, key: str, client: httpx.AsyncClient) -> Place | None:
    if not key:
        return None
    try:
        r = await client.get(
            GEOAPIFY_GEOCODE_URL,
            params={"text": query, "format": "json", "lang": "es", "limit": 1, "apiKey": key},
            headers={"User-Agent": UA},
        )
        if r.status_code != 200:
            return None
        results = (r.json() or {}).get("results") or []
        if not results:
            return None
        first = results[0]
        lat, lon = first.get("lat"), first.get("lon")
        if lat is None or lon is None:
            return None
        lat_f, lon_f = float(lat), float(lon)
        label = str(first.get("formatted") or first.get("name") or query)[:220]
        rtype = str(first.get("result_type") or "").strip()
        return Place(
            label=label,
            lat=lat_f,
            lon=lon_f,
            provider="Geoapify",
            url=_osm_url(lat_f, lon_f),
            details=rtype,
        )
    except Exception:
        return None


async def _geocode_nominatim(query: str, client: httpx.AsyncClient) -> Place | None:
    try:
        r = await client.get(
            NOMINATIM_URL,
            params={"q": query, "format": "jsonv2", "limit": 1, "accept-language": "es"},
            headers={"User-Agent": UA},
        )
        if r.status_code != 200:
            return None
        rows = r.json() or []
        if not isinstance(rows, list) or not rows:
            return None
        first = rows[0]
        lat, lon = first.get("lat"), first.get("lon")
        if lat is None or lon is None:
            return None
        lat_f, lon_f = float(lat), float(lon)
        label = str(first.get("display_name") or query)[:220]
        kind = str(first.get("type") or first.get("category") or "").strip()
        return Place(
            label=label,
            lat=lat_f,
            lon=lon_f,
            provider="Nominatim",
            url=_osm_url(lat_f, lon_f),
            details=kind,
        )
    except Exception:
        return None


async def geocode(query: str, *, inka_key: str = "", geoapify_key: str = "") -> Place:
    """Geocodifica una dirección: InkaMaps (solo Perú) -> Geoapify -> Nominatim."""
    q = " ".join(str(query or "").split())[:240]
    if not q:
        raise MapError("Indica una dirección o lugar para buscar en el mapa.")
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
        if is_peru_address(q) and inka_key:
            place = await _geocode_inkamaps(q, inka_key, client)
            if place is not None:
                return place
        if geoapify_key:
            place = await _geocode_geoapify(q, geoapify_key, client)
            if place is not None:
                return place
        place = await _geocode_nominatim(q, client)
        if place is not None:
            return place
    raise MapError(f"No se pudo localizar «{q}» en los servicios de mapas.")


def _draw_pin(image: Image.Image, *, lat: float, lon: float, provider: str = "") -> bytes:
    """Dibuja un pin rojo con sombra en el centro exacto del mapa y pie de atribución."""
    img = image.convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    cx, cy = img.width // 2, img.height // 2

    # Sombra elíptica en la punta del pin.
    draw.ellipse((cx - 12, cy - 4, cx + 12, cy + 5), fill=(0, 0, 0, 95))

    # Gota/pin clásico apuntando exactamente a (cx, cy).
    head_y = cy - 28
    r = 16
    # Borde blanco exterior
    draw.polygon([(cx, cy + 1), (cx - 14, head_y + 6), (cx + 14, head_y + 6)], fill=(255, 255, 255, 255))
    draw.ellipse((cx - r - 2, head_y - r - 2, cx + r + 2, head_y + r + 2), fill=(255, 255, 255, 255))
    # Cuerpo rojo vibrante
    draw.polygon([(cx, cy - 2), (cx - 12, head_y + 5), (cx + 12, head_y + 5)], fill=(230, 57, 70, 255))
    draw.ellipse((cx - r, head_y - r, cx + r, head_y + r), fill=(230, 57, 70, 255))
    # Punto blanco interior
    draw.ellipse((cx - 6, head_y - 6, cx + 6, head_y + 6), fill=(255, 255, 255, 255))

    # Pie discreto con coordenadas y atribución.
    footer = f"© OpenStreetMap · {provider or 'Mapa'} · {lat:.5f}, {lon:.5f}"
    font = ImageFont.load_default()
    for path in (
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf",
    ):
        try:
            font = ImageFont.truetype(path, 12)
            break
        except OSError:
            continue
    bbox = draw.textbbox((0, 0), footer, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 10, 5
    x0 = img.width - tw - pad_x * 2 - 10
    y0 = img.height - th - pad_y * 2 - 10
    draw.rounded_rectangle(
        (x0, y0, img.width - 10, img.height - 10),
        radius=6,
        fill=(13, 17, 23, 205),
    )
    draw.text((x0 + pad_x, y0 + pad_y - 1), footer, font=font, fill=(230, 237, 243, 255))

    merged = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    merged.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _render_staticmap_sync(
    lat: float,
    lon: float,
    *,
    zoom: int = 16,
    width: int = 800,
    height: int = 500,
    provider: str = "",
) -> bytes:
    from staticmap import CircleMarker, StaticMap

    smap = StaticMap(
        width,
        height,
        url_template=OSM_TILE_URL,
        headers={"User-Agent": UA},
        tile_request_timeout=10,
    )
    # Añade un marcador mínimo para centrar correctamente con staticmap y pintamos encima el pin vectorial.
    smap.add_marker(CircleMarker((lon, lat), "#e63946", 4))
    image = smap.render(zoom=max(3, min(int(zoom or 16), 18)), center=(lon, lat))
    return _draw_pin(image, lat=lat, lon=lon, provider=provider)


async def _render_geoapify_static(
    lat: float,
    lon: float,
    *,
    zoom: int = 16,
    width: int = 800,
    height: int = 500,
    geoapify_key: str,
) -> bytes:
    if not geoapify_key:
        raise MapError("No hay clave de Geoapify para respaldo de mapa estático.")
    params = {
        "style": "osm-bright",
        "width": width,
        "height": height,
        "zoom": max(3, min(int(zoom or 16), 18)),
        "marker": f"lonlat:{lon:.6f},{lat:.6f};type:material;color:#e63946;size:large",
        "apiKey": geoapify_key,
    }
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
        r = await client.get(GEOAPIFY_STATIC_URL, params=params, headers={"User-Agent": UA})
    if r.status_code != 200 or not r.content:
        raise MapError(f"Geoapify Static Maps devolvió HTTP {r.status_code}.")
    with Image.open(io.BytesIO(r.content)) as img:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()


async def render_map_png(
    lat: float,
    lon: float,
    *,
    zoom: int = 16,
    width: int = 800,
    height: int = 500,
    provider: str = "",
    geoapify_key: str = "",
) -> bytes:
    """Genera un PNG con pin usando `staticmap` (OSM) y respaldo en Geoapify Static Maps."""
    try:
        return await asyncio.to_thread(
            _render_staticmap_sync,
            lat,
            lon,
            zoom=zoom,
            width=width,
            height=height,
            provider=provider,
        )
    except Exception:
        if geoapify_key:
            return await _render_geoapify_static(
                lat,
                lon,
                zoom=zoom,
                width=width,
                height=height,
                geoapify_key=geoapify_key,
            )
        raise MapError("No se pudo generar la imagen del mapa con pin.") from None


async def lookup_map(
    query: str,
    *,
    inka_key: str = "",
    geoapify_key: str = "",
    zoom: int = 16,
) -> tuple[Place, bytes, Source]:
    """Geocodifica y genera el PNG con pin; devuelve `(Place, png_bytes, Source)`."""
    zoom = max(3, min(int(zoom or 16), 18))
    place = await geocode(query, inka_key=inka_key, geoapify_key=geoapify_key)
    png = await render_map_png(
        place.lat,
        place.lon,
        zoom=zoom,
        provider=place.provider,
        geoapify_key=geoapify_key,
    )
    extra = f" · {place.details}" if place.details else ""
    body = (
        f"Dirección localizada: {place.label}\n"
        f"Coordenadas: {place.lat:.6f}, {place.lon:.6f} (zoom {zoom})\n"
        f"Proveedor: {place.provider}{extra}\n"
        f"Mapa interactivo: {place.url}\n"
        "Imagen PNG del mapa con pin adjuntada a la respuesta."
    )
    source = Source(1, f"Mapa ({place.provider}): {place.label[:120]}", place.url, body, True)
    return place, png, source


_CATEGORY_RULES = (
    (
        ("taco", "kebab", "kebap", "doner", "shawarma", "burrito", "mexican", "fast food", "comida rapida"),
        "catering.fast_food,catering.restaurant",
    ),
    (
        ("restaurante", "comer", "cenar", "almorzar", "comida", "pizza", "pizzeria", "hamburgues", "burger", "sushi", "ramen", "ceviche", "chifa", "polleria", "tapas", "marisqueria", "asador"),
        "catering.restaurant,catering.fast_food",
    ),
    (("cafe", "cafeteria", "desayuno", "panaderia", "pasteleria", "heladeria"), "catering.cafe,catering.restaurant"),
    (("bar", "pub", "copas", "cerveceria", "discoteca"), "catering.bar,catering.pub"),
    (("hotel", "hostal", "alojamiento", "dormir", "camping"), "accommodation.hotel,accommodation.hostel,accommodation.guest_house"),
    (("farmacia", "botica"), "healthcare.pharmacy"),
    (("hospital", "clinica", "urgencias", "medico", "dentista"), "healthcare.hospital,healthcare.clinic_or_praxis"),
    (("supermercado", "mercado", "tienda", "centro comercial", "mall"), "commercial.supermarket,commercial.shopping_mall,commercial.marketplace"),
    (("gasolinera", "combustible", "grifo"), "service.vehicle.fuel"),
    (("banco", "cajero", "atm"), "service.financial"),
    (("parque", "plaza", "jardin"), "leisure.park"),
    (("museo", "monumento", "turismo", "visitar"), "tourism.sights,entertainment.museum"),
    (("gimnasio", "gym"), "sport.fitness"),
    (("parking", "aparcamiento", "estacionamiento"), "parking"),
)

_STOP_WORDS = {
    "de", "la", "el", "los", "las", "en", "por", "para", "con", "un", "una", "unos", "unas",
    "cerca", "cercano", "cercanos", "cercana", "cercanas", "sitio", "sitios", "lugar", "lugares",
    "local", "locales", "restaurante", "restaurantes", "tienda", "tiendas", "mejor", "mejores",
    "bueno", "buenos", "barato", "baratos", "abierto", "abiertos", "donde", "hay",
}


def _infer_geoapify_categories(what: str) -> str:
    folded = _fold(what)
    for keywords, cats in _CATEGORY_RULES:
        if any(k in folded for k in keywords):
            return cats
    return "catering,commercial,tourism,healthcare,accommodation,service"


def _extract_keywords(what: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", _fold(what))
    words = [t for t in tokens if len(t) >= 3 and t not in _STOP_WORDS]
    # Singulariza suavemente (tacos -> taco) para mejorar coincidencias con Geoapify/OSM.
    out = []
    for w in words:
        base = w[:-1] if len(w) > 4 and w.endswith("s") else w
        if base not in out:
            out.append(base)
    return out


async def _search_places_inkamaps(
    what: str, near: str, key: str, client: httpx.AsyncClient, *, limit: int = 8
) -> list[Place]:
    if not key:
        return []
    headers = {"x-api-key": key, "Accept": "application/json", "User-Agent": UA}
    try:
        r = await client.get(INKA_PLACES_URL, params={"query": f"{what} {near}".strip()}, headers=headers)
        if r.status_code != 200:
            return []
        rows = (((r.json() or {}).get("data") or {}).get("results")) or []
        places = []
        for item in rows[:limit]:
            loc = item.get("location") or {}
            lat, lon = loc.get("lat"), loc.get("lon")
            if lat is None or lon is None:
                continue
            lat_f, lon_f = float(lat), float(lon)
            name = str(item.get("name") or "").strip()
            city = str(item.get("city") or "").strip()
            addr = str(item.get("address") or "").strip()
            label = name.title() if name else near
            if addr:
                label = f"{label} — {addr}"
            elif city:
                label = f"{label} ({city.title()})"
            cat = str(item.get("categoria") or item.get("rubro") or "").strip()
            places.append(
                Place(
                    label=label[:220],
                    lat=lat_f,
                    lon=lon_f,
                    provider="InkaMaps",
                    url=_osm_url(lat_f, lon_f),
                    details=cat,
                )
            )
        return places
    except Exception:
        return []


def _parse_geoapify_feature(feature: dict) -> tuple[Place, str] | None:
    props = feature.get("properties") or {}
    lat, lon = props.get("lat"), props.get("lon")
    if lat is None or lon is None:
        return None
    name = str(props.get("name") or "").strip()
    formatted = str(props.get("formatted") or "").strip()
    if not name and not formatted:
        return None
    lat_f, lon_f = float(lat), float(lon)
    dist = props.get("distance")
    raw = (props.get("datasource") or {}).get("raw") or {}
    cuisine = str(raw.get("cuisine") or "").replace(";", ", ").strip()
    cats = [str(c).split(".")[-1] for c in (props.get("categories") or []) if c]
    bits = []
    if dist is not None:
        d = int(dist)
        bits.append(f"{d} m" if d < 1000 else f"{d / 1000:.1f} km")
    if cuisine:
        bits.append(f"cocina: {cuisine}")
    elif cats:
        bits.append(cats[-1])
    label = f"{name} — {formatted}" if name and formatted and not formatted.startswith(name) else (formatted or name)
    haystack = _fold(f"{name} {formatted} {cuisine} {' '.join(cats)}")
    return (
        Place(
            label=label[:220],
            lat=lat_f,
            lon=lon_f,
            provider="Geoapify Places",
            url=_osm_url(lat_f, lon_f),
            details=" · ".join(bits),
        ),
        haystack,
    )


async def _search_places_geoapify(
    what: str,
    center: Place,
    key: str,
    client: httpx.AsyncClient,
    *,
    radius_km: float = 5.0,
    limit: int = 8,
) -> list[Place]:
    if not key:
        return []
    radius_m = max(500, min(int(float(radius_km or 5.0) * 1000), 30000))
    categories = _infer_geoapify_categories(what)
    keywords = _extract_keywords(what)
    collected: list[tuple[int, Place]] = []
    seen_coords: set[tuple[int, int]] = set()

    def _add_features(features: list, bonus: int = 0):
        for feat in features:
            parsed = _parse_geoapify_feature(feat)
            if not parsed:
                continue
            place, haystack = parsed
            key_pt = (round(place.lat * 10000), round(place.lon * 10000))
            if key_pt in seen_coords:
                continue
            seen_coords.add(key_pt)
            score = bonus
            for kw in keywords:
                if kw in haystack:
                    score += 10
            if any(k in haystack for k in ("taco", "kebab", "kebap", "doner", "mexican", "tex-mex")) and any(
                k in _fold(what) for k in ("taco", "kebab", "burrito")
            ):
                score += 4
            collected.append((score, place))

    base_params = {
        "categories": categories,
        "filter": f"circle:{center.lon:.6f},{center.lat:.6f},{radius_m}",
        "bias": f"proximity:{center.lon:.6f},{center.lat:.6f}",
        "lang": "es",
        "apiKey": key,
    }

    # 1. Intento dirigido por nombre con la palabra clave principal (ej. "taco").
    if keywords:
        try:
            r = await client.get(
                GEOAPIFY_PLACES_URL,
                params={**base_params, "name": keywords[0], "limit": limit},
                headers={"User-Agent": UA},
            )
            if r.status_code == 200:
                _add_features((r.json() or {}).get("features") or [], bonus=25)
        except Exception:
            pass

    # 2. Búsqueda amplia por categoría en la zona para dar alternativas cercanas reales.
    if len(collected) < limit:
        try:
            r2 = await client.get(
                GEOAPIFY_PLACES_URL,
                params={**base_params, "limit": max(limit * 3, 20)},
                headers={"User-Agent": UA},
            )
            if r2.status_code == 200:
                _add_features((r2.json() or {}).get("features") or [], bonus=0)
        except Exception:
            pass

    collected.sort(key=lambda item: -item[0])
    return [place for _, place in collected[:limit]]


async def _search_places_nominatim(
    what: str, near: str, client: httpx.AsyncClient, *, limit: int = 6
) -> list[Place]:
    try:
        r = await client.get(
            NOMINATIM_URL,
            params={
                "q": f"{what} {near}".strip(),
                "format": "jsonv2",
                "limit": limit,
                "accept-language": "es",
            },
            headers={"User-Agent": UA},
        )
        if r.status_code != 200:
            return []
        rows = r.json() or []
        places = []
        for item in rows if isinstance(rows, list) else []:
            lat, lon = item.get("lat"), item.get("lon")
            if lat is None or lon is None:
                continue
            lat_f, lon_f = float(lat), float(lon)
            label = str(item.get("display_name") or "").strip()[:220]
            kind = str(item.get("type") or item.get("category") or "").strip()
            places.append(
                Place(
                    label=label,
                    lat=lat_f,
                    lon=lon_f,
                    provider="Nominatim",
                    url=_osm_url(lat_f, lon_f),
                    details=kind,
                )
            )
        return places
    except Exception:
        return []


async def search_places(
    what: str,
    near: str,
    *,
    inka_key: str = "",
    geoapify_key: str = "",
    radius_km: float = 5.0,
    limit: int = 8,
) -> tuple[Place, list[Place]]:
    """Busca lugares/negocios cercanos a `near`: InkaMaps (Perú) -> Geoapify Places -> Nominatim."""
    what_q = " ".join(str(what or "").split())[:120]
    near_q = " ".join(str(near or "").split())[:180]
    if not near_q:
        raise MapError("Indica una ciudad, barrio o dirección para buscar sitios cercanos.")
    center = await geocode(near_q, inka_key=inka_key, geoapify_key=geoapify_key)
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
        if is_peru_address(near_q) and inka_key:
            places = await _search_places_inkamaps(what_q, near_q, inka_key, client, limit=limit)
            if places:
                return center, places
        if geoapify_key:
            places = await _search_places_geoapify(
                what_q, center, geoapify_key, client, radius_km=radius_km, limit=limit
            )
            if places:
                return center, places
        places = await _search_places_nominatim(what_q, near_q, client, limit=limit)
        return center, places


def _load_font(size: int):
    for path in (
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
        "/usr/share/fonts/liberation-sans/LiberationSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _make_numbered_pin_bytes(number: int) -> io.BytesIO:
    """Crea un pin rojo vectorial numerado (36×48 px) con punta exacta en (18, 46)."""
    w, h = 36, 48
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx, head_y, r = 18, 17, 14
    draw.ellipse((cx - 8, 42, cx + 8, 47), fill=(0, 0, 0, 85))
    draw.polygon([(cx, 46), (cx - 12, head_y + 5), (cx + 12, head_y + 5)], fill=(255, 255, 255, 255))
    draw.ellipse((cx - r - 2, head_y - r - 2, cx + r + 2, head_y + r + 2), fill=(255, 255, 255, 255))
    draw.polygon([(cx, 44), (cx - 10, head_y + 4), (cx + 10, head_y + 4)], fill=(230, 57, 70, 255))
    draw.ellipse((cx - r, head_y - r, cx + r, head_y + r), fill=(230, 57, 70, 255))
    txt = str(number)
    font = _load_font(14 if len(txt) == 1 else 12)
    bbox = draw.textbbox((0, 0), txt, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((cx - tw / 2 - bbox[0], head_y - th / 2 - bbox[1]), txt, font=font, fill=(255, 255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _render_multi_pin_sync(
    places: list[Place],
    *,
    width: int = 800,
    height: int = 500,
    provider: str = "",
) -> bytes:
    from staticmap import IconMarker, StaticMap

    smap = StaticMap(
        width,
        height,
        padding_x=48,
        padding_y=48,
        url_template=OSM_TILE_URL,
        headers={"User-Agent": UA},
        tile_request_timeout=10,
    )
    for idx, p in enumerate(places[:10], start=1):
        smap.add_marker(IconMarker((p.lon, p.lat), _make_numbered_pin_bytes(idx), 18, 46))
    image = smap.render()
    # Pie de atribución discreto.
    img = image.convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    footer = f"© OpenStreetMap · {provider or 'Mapa'} · {len(places[:10])} ubicaciones"
    font = _load_font(12)
    bbox = draw.textbbox((0, 0), footer, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 10, 5
    x0 = img.width - tw - pad_x * 2 - 10
    y0 = img.height - th - pad_y * 2 - 10
    draw.rounded_rectangle((x0, y0, img.width - 10, img.height - 10), radius=6, fill=(13, 17, 23, 205))
    draw.text((x0 + pad_x, y0 + pad_y - 1), footer, font=font, fill=(230, 237, 243, 255))
    merged = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    merged.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


async def lookup_nearby_map(
    what: str,
    near: str,
    *,
    inka_key: str = "",
    geoapify_key: str = "",
    radius_km: float = 5.0,
    limit: int = 8,
) -> tuple[Place, list[Place], bytes, Source]:
    """Busca lugares cercanos y genera mapa PNG con pines numerados."""
    center, places = await search_places(
        what,
        near,
        inka_key=inka_key,
        geoapify_key=geoapify_key,
        radius_km=radius_km,
        limit=limit,
    )
    provider = places[0].provider if places else center.provider
    if len(places) >= 2:
        try:
            png = await asyncio.to_thread(_render_multi_pin_sync, places, provider=provider)
        except Exception:
            png = await render_map_png(
                places[0].lat,
                places[0].lon,
                zoom=14,
                provider=provider,
                geoapify_key=geoapify_key,
            )
    elif len(places) == 1:
        png = await render_map_png(
            places[0].lat,
            places[0].lon,
            zoom=16,
            provider=provider,
            geoapify_key=geoapify_key,
        )
    else:
        png = await render_map_png(
            center.lat,
            center.lon,
            zoom=14,
            provider=center.provider,
            geoapify_key=geoapify_key,
        )

    if places:
        rows = []
        for idx, p in enumerate(places, start=1):
            extra = f" ({p.details})" if p.details else ""
            rows.append(f"{idx}. {p.label}{extra} — {p.url}")
        body = (
            f"Zona buscada: {center.label} ({center.lat:.5f}, {center.lon:.5f})\n"
            f"Búsqueda en {provider} para «{what}» (radio {radius_km:g} km):\n"
            + "\n".join(rows)
            + "\nImagen PNG del mapa con pines numerados adjuntada a la respuesta. "
            "Si buscas una especialidad muy concreta no etiquetada en OpenStreetMap, puedes complementar "
            "con una sola llamada a web_search sin repetir búsquedas."
        )
    else:
        body = (
            f"Zona localizada: {center.label} ({center.lat:.5f}, {center.lon:.5f})\n"
            f"No hay resultados etiquetados en {provider} para «{what}» en {radius_km:g} km. "
            "Imagen PNG del mapa de la zona adjuntada; puedes complementar con web_search."
        )
    source = Source(
        1,
        f"Mapa ({provider}): {what} en {center.label[:80]}",
        center.url,
        body,
        True,
    )
    return center, places, png, source


__all__ = [
    "MapError",
    "Place",
    "geocode",
    "is_peru_address",
    "lookup_map",
    "lookup_nearby_map",
    "render_map_png",
    "search_places",
]
