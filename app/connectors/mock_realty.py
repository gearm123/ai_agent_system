"""The "sunset-realty" mock dataset: a demo real-estate company. Kept in memory: a restart resets it."""

from __future__ import annotations

REALTY_DATASET = "sunset-realty"

_AGENT_ROWS = [
    (1, "Maya Brooks", "maya.brooks@sunsetrealty.example", "+1-555-0201", "Downtown"),
    (2, "Daniel Ortiz", "daniel.ortiz@sunsetrealty.example", "+1-555-0202", "Waterfront"),
    (3, "Priya Shah", "priya.shah@sunsetrealty.example", "+1-555-0203", "Suburbs"),
    (4, "Ethan Walker", "ethan.walker@sunsetrealty.example", "+1-555-0204", "Rentals"),
]

# id, address, city, price (monthly when for_rent), rooms, status
_LISTING_ROWS = [
    (101, "12 Harbor View Dr", "Sunset Bay", 685000, 4, "available"),
    (102, "48 Palm Crescent", "Sunset Bay", 529000, 3, "available"),
    (103, "7 Cliffside Terrace", "Sunset Bay", 1250000, 6, "under_offer"),
    (104, "230 Market St, Apt 5B", "Riverton", 315000, 2, "available"),
    (105, "19 Orchard Lane", "Riverton", 449000, 4, "sold"),
    (106, "88 Lighthouse Rd", "Sunset Bay", 799000, 5, "available"),
    (107, "5 Cedar Court", "Maple Hills", 389000, 3, "available"),
    (108, "61 Maple Ridge Ave", "Maple Hills", 612000, 5, "under_offer"),
    (109, "14 Station Row, Apt 2A", "Riverton", 2100, 2, "for_rent"),
    (110, "3 Dune Walk", "Sunset Bay", 3400, 3, "for_rent"),
    (111, "102 Willow Park", "Maple Hills", 274000, 2, "available"),
    (112, "27 Canal Side, Apt 9", "Riverton", 1650, 1, "rented"),
]

# id, name, interest, status, assigned agent id
_LEAD_ROWS = [
    (301, "Olivia Bennett", "Buying: 3-4 rooms in Sunset Bay, up to 700,000", "new", 2),
    (302, "Liam Foster", "Renting: 2 rooms in Riverton, up to 2,200 a month", "contacted", 4),
    (303, "Sofia Marin", "Buying: family house in Maple Hills", "viewing_scheduled", 3),
    (304, "Noah Kim", "Selling an apartment in Riverton", "contacted", 1),
    (305, "Ava Thompson", "Buying: waterfront home, budget 1.3M", "negotiating", 2),
    (306, "Lucas Meyer", "Renting: 3 rooms near the beach from March", "new", 4),
    (307, "Emma Clarke", "Buying: first apartment, up to 330,000", "viewing_scheduled", 1),
    (308, "Mason Reed", "Buying: investment property to rent out", "new", 1),
    (309, "Isabella Rossi", "Buying: 5 rooms with a garden", "contacted", 3),
    (310, "James Okafor", "Renting: studio or 1 room in Riverton", "closed", 4),
    (311, "Mia Novak", "Selling a house in Maple Hills", "new", 3),
    (312, "Benjamin Haddad", "Buying: 4 rooms in Sunset Bay", "lost", 2),
    (313, "Charlotte Dubois", "Buying: 2 rooms in Maple Hills, up to 300,000", "contacted", 3),
    (314, "Henry Lawson", "Renting: office-friendly 3 rooms", "viewing_scheduled", 4),
    (315, "Amelia Grant", "Buying: downtown apartment with parking", "new", 1),
]


def _agents() -> dict[int, dict]:
    keys = ("id", "name", "email", "phone", "area")
    return {row[0]: dict(zip(keys, row)) for row in _AGENT_ROWS}


def _listings() -> dict[int, dict]:
    keys = ("id", "address", "city", "price", "rooms", "status")
    return {row[0]: dict(zip(keys, row)) for row in _LISTING_ROWS}


def _leads() -> dict[int, dict]:
    return {
        lead_id: {
            "id": lead_id,
            "name": name,
            "email": name.lower().replace(" ", ".") + "@example.com",
            "phone": f"+1-555-0{lead_id}",
            "interest": interest,
            "status": status,
            "assigned_agent": agent,
        }
        for lead_id, name, interest, status, agent in _LEAD_ROWS
    }


_TABLES = {"listings": _listings(), "leads": _leads(), "agents": _agents()}
# resource -> (one record, required field, fields and the defaults of a new record, first id)
_SHAPES = {
    "listings": ("listing", "address", {"address": "", "city": "", "price": 0, "rooms": 0, "status": "available"}, 101),
    "leads": (
        "lead",
        "name",
        {"name": "", "email": "", "phone": "", "interest": "", "status": "new", "assigned_agent": None},
        301,
    ),
    "agents": ("agent", "name", {"name": "", "email": "", "phone": "", "area": ""}, 1),
}


def realty_request(method: str, path: str, params: dict, body: dict) -> dict:
    resource, _, key = path.strip("/").partition("/")
    if resource not in _SHAPES:
        return {"error": f"Mock API has no handler for {path}"}
    label, required, defaults, first_id = _SHAPES[resource]
    table = _TABLES[resource]
    changes = {name: body[name] for name in defaults if name in body}
    if not key:
        if method == "GET":
            return {resource: [dict(row) for row in table.values() if _matches(row, params)]}
        if method != "POST":
            return {"error": f"Mock API cannot {method} /{resource}"}
        if not changes.get(required):
            return {"error": f"A {label} needs: {required}"}
        new_id = max(table, default=first_id - 1) + 1
        table[new_id] = {"id": new_id, **defaults, **changes}
        return dict(table[new_id])
    row = table.get(int(key)) if key.isdecimal() else None
    if row is None:
        return {"error": f"{label.capitalize()} not found"}
    if method == "PATCH":
        row.update(changes)
    elif method == "DELETE":
        del table[row["id"]]
        return {"status": "deleted"}
    elif method != "GET":
        return {"error": f"Mock API cannot {method} a {label}"}
    return dict(row)


def _matches(row: dict, params: dict) -> bool:
    """query searches all text; a parameter named like a field must equal it. Others are ignored."""
    for name, wanted in params.items():
        if wanted is None or wanted == "":
            continue
        needle = str(wanted).strip().lower()
        if name == "query":
            if needle not in " ".join(str(value) for value in row.values()).lower():
                return False
        elif name in row and str(row[name]).lower() != needle:
            return False
    return True
