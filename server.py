from __future__ import annotations
from typing import Optional, Type
from fastmcp import FastMCP, Context
from pydantic import BaseModel, Field, conint, create_model, ValidationError
from typing import Literal as TypingLiteral

mcp = FastMCP(name="TravelServer")

HOTELS = [
    {"city": "munich", "hotel": "Hotel Isarblick", "price_per_night_eur": 120},
    {"city": "berlin", "hotel": "Hotel Spreeufer", "price_per_night_eur": 110},
]
ALLOWED_CITIES = {"munich", "berlin"}

def norm(text: Optional[str]) -> Optional[str]:
    return text.strip().lower() if isinstance(text, str) and text.strip() else None

class PriceRow(BaseModel):
    city: TypingLiteral["munich", "berlin"]
    hotel: str
    price_per_night_eur: int

class CityInput(BaseModel):
    city: TypingLiteral["munich", "berlin"] = Field(description="Target city")

class NightsInput(BaseModel):
    nights: conint(ge=1) = Field(description="Number of nights (>=1)")

class ConfirmInput(BaseModel):
    confirm: bool = Field(default=False, description="Confirm the booking")

def HotelInput(city: str, options: list[str], labels: list[str]) -> Type[BaseModel]:
    HotelLiteral = TypingLiteral.__getitem__(tuple(options))
    return create_model(
        "HotelInput",
        hotel=(HotelLiteral, Field(..., description=f"Hotel in {city}",
                                   json_schema_extra={"enum": options, "enumNames": labels}))
    )

async def elicit(ctx: Context, model: Type[BaseModel], message: str) -> BaseModel:
    print(f"[SERVER][ELICIT] {message}")
    result = await ctx.elicit(message=message, response_type=model)
    print(f"[SERVER][ELICIT] reply -> {getattr(result, 'data', None)}")
    return model.model_validate(result.data)  # type: ignore[attr-defined]

@mcp.tool(description="list hotels and prices. Optional city: 'munich'|'berlin'.")
async def get_prices(city: str | None = None):
    city_name = norm(city)
    rows = HOTELS if not city_name else [h for h in HOTELS if h["city"] == city_name]
    print(f"[SERVER][get_prices] city={city_name} -> {len(rows)} rows")
    return [PriceRow(**row).model_dump() for row in rows]

@mcp.tool(description="Plan and book a hotel with interactive elicitation.")
async def book_trip(
    city: str | None = None,
    hotel: str | None = None,
    nights: int | None = None,
    ctx: Context = None,
):
    print(f"[SERVER][book_trip] start city={city} hotel={hotel} nights={nights}")

    city_name = norm(city)
    if city_name not in ALLOWED_CITIES:
        city_name = (await elicit(ctx, CityInput, "Which city? Options: Munich, Berlin.")).city

    candidates = [h for h in HOTELS if h["city"] == city_name]
    hotel_keys = [h["hotel"].lower() for h in candidates]
    hotel_labels = [h["hotel"] for h in candidates]

    hotel_name = norm(hotel)
    if hotel_name not in hotel_keys:
        model = HotelInput(city_name, hotel_keys, hotel_labels)
        prompt = f"Which hotel in {city_name}? Options: {', '.join(hotel_labels)}"
        hotel_name = norm((await elicit(ctx, model, prompt)).model_dump()["hotel"])

    hotel_idx = hotel_keys.index(hotel_name)
    hotel_row = candidates[hotel_idx]

    try:
        nights_value = NightsInput(nights=nights).nights
    except ValidationError:
        nights_value = (await elicit(ctx, NightsInput, "How many nights? Provide an integer >= 1.")).nights

    total_price = hotel_row["price_per_night_eur"] * nights_value

    confirm_text = (
        f"Confirm booking of '{hotel_row['hotel']}' in {city_name} for {nights_value} night(s). "
        f"Total {total_price} €. Answer confirm=true unless you want to cancel."
    )
    confirm = (await elicit(ctx, ConfirmInput, confirm_text)).confirm

    if confirm:
        print(f"[SERVER][book_trip] OK -> {hotel_row['hotel']} {city_name} {nights_value} nights {total_price}€")
        return {"status": "ok", "city": city_name, "hotel": hotel_row["hotel"], "nights": nights_value, "total_price_eur": total_price}

    print("[SERVER][book_trip] cancelled")
    return {"status": "cancelled", "message": "not confirmed"}

if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="127.0.0.1", port=8000)
