"""Tools the agent can call. Each tool is an async function returning a string or JSON-able value."""

import ast
import asyncio
import datetime as dt
import ipaddress
import json
import math
import operator
import os
import socket
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from bs4 import BeautifulSoup
from openai import AsyncOpenAI

from . import db, files

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AgenticAIBot/1.0)",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = httpx.Timeout(15.0)


# ---------------------------------------------------------------- calculator
_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _factorial(n):
    if n > 1000:
        raise ValueError("factorial argument too large")
    return math.factorial(int(n))


_FUNCS = {n: getattr(math, n) for n in (
    "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "log", "log10", "log2",
    "exp", "floor", "ceil", "degrees", "radians", "hypot",
)}
_FUNCS.update(abs=abs, round=round, min=min, max=max, factorial=_factorial)
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("exponent too large")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCS and not node.keywords):
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    raise ValueError(f"unsupported expression element: {ast.dump(node)[:60]}")


async def calculator(expression: str):
    expr = expression.replace("^", "**")
    result = _eval(ast.parse(expr, mode="eval"))
    return {"expression": expression, "result": result}


# ---------------------------------------------------------------- time
async def get_current_time(timezone: str = "UTC"):
    try:
        tz = ZoneInfo(timezone)
    except ZoneInfoNotFoundError:
        return f"Unknown timezone '{timezone}'. Use an IANA name like 'Asia/Kolkata' or 'America/New_York'."
    now = dt.datetime.now(tz)
    return {"timezone": timezone, "datetime": now.isoformat(timespec="seconds"),
            "weekday": now.strftime("%A")}


# ---------------------------------------------------------------- weather
_WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog",
    48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Dense drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Heavy freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Rain showers",
    81: "Heavy rain showers", 82: "Violent rain showers", 85: "Snow showers",
    86: "Heavy snow showers", 95: "Thunderstorm", 96: "Thunderstorm with hail",
    99: "Severe thunderstorm with hail",
}


async def get_weather(location: str):
    async with httpx.AsyncClient(timeout=TIMEOUT, headers=HEADERS) as client:
        geo = (await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": location, "count": 1},
        )).json()
        if not geo.get("results"):
            return f"Could not find a place called '{location}'."
        place = geo["results"][0]
        data = (await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": place["latitude"], "longitude": place["longitude"],
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max",
                "timezone": "auto", "forecast_days": 3,
            },
        )).json()
    cur = data["current"]
    daily = data["daily"]
    return {
        "location": f"{place['name']}, {place.get('admin1', '')}, {place.get('country', '')}".replace(", ,", ","),
        "current": {
            "temperature_c": cur["temperature_2m"],
            "feels_like_c": cur["apparent_temperature"],
            "humidity_pct": cur["relative_humidity_2m"],
            "wind_kmh": cur["wind_speed_10m"],
            "conditions": _WMO.get(cur["weather_code"], "Unknown"),
        },
        "forecast": [
            {
                "date": daily["time"][i],
                "min_c": daily["temperature_2m_min"][i],
                "max_c": daily["temperature_2m_max"][i],
                "conditions": _WMO.get(daily["weather_code"][i], "Unknown"),
                "rain_chance_pct": daily["precipitation_probability_max"][i],
            }
            for i in range(len(daily["time"]))
        ],
    }


# ---------------------------------------------------------------- web search
# Uses OpenAI's search-enabled model with the same API key, so no extra search provider is needed.
_openai = None


async def web_search(query: str):
    global _openai
    if _openai is None:
        _openai = AsyncOpenAI()
    resp = await _openai.responses.create(
        model=os.getenv("SEARCH_MODEL", "gpt-4o-mini"),
        tools=[{"type": "web_search"}],
        input=f"Search the web and give a factual, detailed summary with key facts, dates and numbers for: {query}",
    )
    sources, seen = [], set()
    for item in resp.output:
        if item.type != "message":
            continue
        for part in item.content:
            for ann in getattr(part, "annotations", None) or []:
                if ann.type == "url_citation" and ann.url not in seen:
                    seen.add(ann.url)
                    sources.append({"title": ann.title, "url": ann.url})
    return {"query": query, "findings": resp.output_text, "sources": sources}


# ---------------------------------------------------------------- wikipedia
# Wikimedia requires a descriptive User-Agent with contact info: https://w.wiki/4wJS
def _wiki_headers():
    contact = os.getenv("BOT_CONTACT", "").strip()
    ua = "AgenticAIBot/1.0" + (f" ({contact})" if contact else "") + f" httpx/{httpx.__version__}"
    return {"User-Agent": ua}


async def search_wikipedia(query: str):
    async with httpx.AsyncClient(timeout=TIMEOUT, headers=_wiki_headers()) as client:
        resp = await client.get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "format": "json", "generator": "search", "gsrsearch": query,
            "gsrlimit": 3, "prop": "extracts|info", "exintro": 1, "explaintext": 1,
            "exlimit": 3, "inprop": "url",
        })
    if resp.status_code == 403:
        return ("Wikipedia refused the request. Set BOT_CONTACT in .env to an email or URL "
                "(required by Wikimedia's User-Agent policy), or use web_search instead.")
    resp.raise_for_status()
    data = resp.json()
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    if not pages:
        return f"No Wikipedia articles found for '{query}'."
    return [{"title": p["title"], "url": p.get("fullurl"),
             "summary": (p.get("extract") or "")[:1500]} for p in pages]


# ---------------------------------------------------------------- fetch webpage
async def _assert_public_host(url: str):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("only http(s) URLs are allowed")
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(parsed.hostname, None, proto=socket.IPPROTO_TCP)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError("refusing to fetch private or local network addresses")


async def fetch_webpage(url: str):
    async with httpx.AsyncClient(timeout=TIMEOUT, headers=HEADERS, follow_redirects=False) as client:
        for _ in range(5):
            await _assert_public_host(url)
            resp = await client.get(url)
            if resp.is_redirect:
                url = urljoin(url, resp.headers["location"])
                continue
            break
        else:
            return "Too many redirects."
    ctype = resp.headers.get("content-type", "")
    if "html" not in ctype and "text" not in ctype and "json" not in ctype:
        return f"Unsupported content type: {ctype}"
    if "html" not in ctype:
        return {"url": url, "status": resp.status_code, "text": resp.text[:8000]}
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "svg", "form", "aside"]):
        tag.decompose()
    lines = [ln.strip() for ln in soup.get_text("\n").splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    return {
        "url": url,
        "status": resp.status_code,
        "title": soup.title.get_text(strip=True) if soup.title else "",
        "text": text[:8000] + ("\n...[truncated]" if len(text) > 8000 else ""),
    }


# ---------------------------------------------------------------- notes (long-term memory)
# Stored in the PostgreSQL `notes` table. Titles are unique case-insensitively (unique index on
# lower(title)), so saving an existing title overwrites it and moves it to the end of the list.
async def save_note(title: str, content: str):
    with db.cursor() as cur:
        cur.execute(
            """INSERT INTO notes (title, content, saved_at) VALUES (%s, %s, now())
               ON CONFLICT (lower(title)) DO UPDATE
                       SET title = EXCLUDED.title,
                           content = EXCLUDED.content,
                           saved_at = EXCLUDED.saved_at""",
            (title, content),
        )
        cur.execute("SELECT count(*) AS n FROM notes")
        total = cur.fetchone()["n"]
    return f"Saved note '{title}'. Total notes: {total}."


async def read_notes(query: str = ""):
    sql = "SELECT title, content, saved_at FROM notes"
    params = ()
    if query:
        # position(), not ILIKE, so that % and _ in the query stay literal
        sql += " WHERE strpos(lower(title), lower(%s)) > 0 OR strpos(lower(content), lower(%s)) > 0"
        params = (query, query)
    with db.cursor() as cur:
        cur.execute(sql + " ORDER BY saved_at, id", params)
        notes = [{"title": r["title"], "content": r["content"],
                  "saved_at": r["saved_at"].isoformat(timespec="seconds")} for r in cur]
    return notes or "No notes found."


async def delete_note(title: str):
    with db.cursor() as cur:
        cur.execute("DELETE FROM notes WHERE lower(title) = lower(%s)", (title,))
        if cur.rowcount == 0:
            return f"No note titled '{title}'."
    return f"Deleted note '{title}'."


# ---------------------------------------------------------------- registry
def _fn(name, description, properties=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": required or []},
    }}


TOOL_SCHEMAS = [
    _fn("web_search", "Search the web for current information (news, prices, recent events, facts). "
        "Returns a summary of findings plus source URLs.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("fetch_webpage", "Download a web page and return its readable text. Use after web_search to read a source.",
        {"url": {"type": "string"}}, ["url"]),
    _fn("search_wikipedia", "Search Wikipedia and return summaries of the top matching articles.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("get_weather", "Get current weather and a 3-day forecast for a city or place.",
        {"location": {"type": "string", "description": "City name, e.g. 'Bengaluru'"}}, ["location"]),
    _fn("calculator", "Evaluate a math expression exactly. Supports + - * / // % ** ^, sqrt, sin, cos, log, exp, factorial, pi, e.",
        {"expression": {"type": "string"}}, ["expression"]),
    _fn("get_current_time", "Get the current date and time in an IANA timezone.",
        {"timezone": {"type": "string", "description": "e.g. 'UTC', 'Asia/Kolkata', 'Europe/London'"}}),
    _fn("save_note", "Save a note to long-term memory (persists across chats). Overwrites a note with the same title.",
        {"title": {"type": "string"}, "content": {"type": "string"}}, ["title", "content"]),
    _fn("read_notes", "Read notes from long-term memory, optionally filtered by a search query.",
        {"query": {"type": "string"}}),
    _fn("delete_note", "Delete a note from long-term memory by title.",
        {"title": {"type": "string"}}, ["title"]),
]

TOOL_SCHEMAS += files.TOOL_SCHEMAS

TOOLS = {
    **files.TOOLS,
    "web_search": web_search, "fetch_webpage": fetch_webpage, "search_wikipedia": search_wikipedia,
    "get_weather": get_weather, "calculator": calculator, "get_current_time": get_current_time,
    "save_note": save_note, "read_notes": read_notes, "delete_note": delete_note,
}


async def run_tool(name: str, arguments: str) -> str:
    fn = TOOLS.get(name)
    if fn is None:
        return f"Error: unknown tool '{name}'."
    try:
        args = json.loads(arguments or "{}")
        result = await asyncio.wait_for(fn(**args), timeout=30)
    except Exception as exc:  # report tool errors back to the model so it can recover
        return f"Error running {name}: {type(exc).__name__}: {exc}"
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
