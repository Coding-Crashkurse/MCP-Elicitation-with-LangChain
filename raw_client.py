import asyncio
import re
from typing import Optional, Dict, Any
from fastmcp import Client
from fastmcp.client.elicitation import ElicitRequestParams, ElicitResult
from fastmcp.client.transports import StreamableHttpTransport

INTENT: Dict[str, Any] = {"city": None, "hotel": None, "nights": None}

def _norm(s: Optional[str]) -> Optional[str]:
    return s.strip().lower() if isinstance(s, str) and s.strip() else None

def _extract_options(msg: str):
    m = re.search(r"options:\s*(.+)$", msg, re.IGNORECASE)
    if not m:
        return []
    return [t.strip().lower() for t in re.split(r"[,|/]", m.group(1)) if t.strip()]

def _schema_info(params: ElicitRequestParams):
    sch = getattr(params, "requested_schema", None) or getattr(params, "requestedSchema", None) or {}
    props = sch.get("properties") or {}
    if len(props) == 1:
        field, spec = next(iter(props.items()))
    else:
        field, spec = "value", props.get("value", {})
    return field, spec

async def elicitation_handler(message: str, response_type: Optional[type], params: ElicitRequestParams, context):
    field, spec = _schema_info(params)
    enum = spec.get("enum") or []
    typ = (spec.get("type") or "").lower()
    minimum = spec.get("minimum") or 1

    if field == "city":
        v = _norm(INTENT.get("city"))
        val = v if (v and ((not enum) or v in enum)) else (enum[0] if enum else "munich")
    elif field == "hotel":
        wanted = _norm(INTENT.get("hotel"))
        opts = enum or _extract_options(message)
        val = wanted if wanted and ((not opts) or wanted in opts) else (opts[0] if opts else "hotel isarblick")
    elif field == "nights" or typ == "integer":
        n = INTENT.get("nights")
        val = n if isinstance(n, int) and n >= minimum else max(2, minimum)
    elif typ == "boolean" or field in {"confirm", "confirmation"}:
        print(f"\n[Server]: {message}")
        ans = input("Type 'yes' to confirm, ENTER to decline, 'cancel' to abort: ").strip().lower()
        if ans == "cancel":
            return ElicitResult(action="cancel")
        if ans == "yes":
            return ElicitResult(action="accept", content={"confirm": True})
        return ElicitResult(action="decline")
    else:
        val = enum[0] if enum else (_norm(INTENT.get("city")) or _norm(INTENT.get("hotel")) or "yes")

    return ElicitResult(action="accept", content={field: val})

def _print_hotels(rows):
    if not isinstance(rows, list):
        print("Unexpected format:", rows); return
    if not rows:
        print("No hotels found."); return
    print("\nAvailable hotels:")
    print("-" * 48)
    for r in rows:
        print(f"{r['city']:>6} | {r['hotel']:<20} | {r['price_per_night_eur']} €/night")
    print("-" * 48)

async def main():
    client = Client(
        StreamableHttpTransport(url="http://127.0.0.1:8000/mcp/"),
        elicitation_handler=elicitation_handler,
    )
    async with client:
        res_all = await client.call_tool("get_prices", {})
        _print_hotels(res_all.data)

        city = input("\nChoose city (munich|berlin): ").strip()
        INTENT["city"] = city

        try:
            res_city = await client.call_tool("get_prices", {"city": city})
            _print_hotels(res_city.data)
        except Exception as ex:
            print("Failed to load city prices:", ex); return

        hotel = input("Hotel (e.g. 'Hotel Isarblick'): ").strip()
        INTENT["hotel"] = hotel

        nights_s = input("Nights (>=1): ").strip()
        try:
            INTENT["nights"] = int(nights_s)
        except ValueError:
            print("Invalid nights."); return

        booking = await client.call_tool("book_trip", {"city": city, "hotel": hotel, "nights": INTENT["nights"]})
        print("\nBooking result:", booking.data)

if __name__ == "__main__":
    asyncio.run(main())
