"""OpenPLZ address validation."""
import re
import httpx

async def check_address(text):
    match = re.search(r"^(.+?)\s+(\d+[a-zA-Z]?)\s*[, ]*\s*(?:(\d{5})\s*)?(.+?)\s*[.!?]?$", text.strip(), re.I)
    if not match:
        return None
    street, house, postal, city = match.groups()
    city = re.sub(r"^in\s+", "", city, flags=re.I)
    street = re.sub(r"^(?:die |nach |in der )", "", street, flags=re.I)
    params = {"name": street, "locality": city}
    if postal:
        params["postalCode"] = postal
    async with httpx.AsyncClient(timeout=6) as client:
        response = await client.get("https://openplzapi.org/de/Streets", params=params)
        response.raise_for_status()
        rows = response.json()
    matches = {(x["name"], x["postalCode"], x["locality"]) for x in rows if x["name"].casefold() == street.casefold() and x["locality"].casefold() == city.casefold() and (not postal or x["postalCode"] == postal)}
    if len(matches) != 1:
        return None
    s, p, c = matches.pop()
    return f"{s} {house}, {p} {c}"

