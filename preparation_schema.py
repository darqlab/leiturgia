"""Canonical preparation payload validation; never accepts live-control intents."""
from copy import deepcopy
from datetime import date
import uuid

import hymnal
import songlib
from preparation_store import PreparationError, valid_id, validate_document

COMMON = {"item_id", "type", "title", "timed", "minutes", "enabled"}
ITEM_FIELDS = {
    "participant": COMMON | {"part", "participant"},
    "song": COMMON | {"part", "hymn_number", "hymn_lang", "lyrics_key"},
    "content": COMMON | {"content"},
}
PROGRAM_FIELDS = {"name", "time", "items"}
FOLLOWUP_FIELDS = {"service_date", "service_type"}
LAN_ROOT_FIELDS = {"church", "date", "pianist", "song_leader", "service_team", "service_programs"}
LAN_MEDIA_FIELDS = COMMON | {"part", "url", "media_type", "autoplay", "loop", "muted", "volume", "filename"}


def invalid(message, code="invalid_preparation", status=422):
    raise PreparationError(status, code, message)


def object_fields(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - allowed or not set(required) <= set(value):
        invalid("Unexpected or missing preparation fields.")


def text(value, name, maximum, *, nonempty=False):
    if not isinstance(value, str) or len(value) > maximum or (nonempty and not value.strip()):
        invalid(f"Invalid {name}.")
    return value


def new_uuid(value):
    try:
        parsed = uuid.UUID(value)
        if parsed.version != 4 or str(parsed) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        invalid("New IDs must be UUIDv4 strings.")
    return value


def validate_item_fields(item):
    for name in ("title", "part", "participant"):
        if name in item:
            text(item[name], name, 200)
    if "content" in item:
        text(item["content"], "content", 10_000)
    for flag in ("timed", "enabled"):
        if flag in item and type(item[flag]) is not bool:
            invalid(f"{flag} must be boolean.")
    if "minutes" in item and (type(item["minutes"]) is not int or not 1 <= item["minutes"] <= 240):
        invalid("Minutes must be an integer from 1 to 240.")
    if "hymn_number" in item:
        text(item["hymn_number"], "hymn number", 32)
    if "hymn_lang" in item and item["hymn_lang"] not in ("en", "tl"):
        invalid("Invalid hymn language.")
    if "lyrics_key" in item:
        text(item["lyrics_key"], "lyrics reference", 200)


def reference_exists(item):
    key = item.get("lyrics_key", "")
    number = item.get("hymn_number", "")
    lang = item.get("hymn_lang", "en")
    if isinstance(number, str) and number.isdecimal() and (not key or key == f"{lang}-{int(number)}"):
        return bool(hymnal.get_by_number(int(number), lang))
    if key:
        ref = songlib.parse_ref(key)
        return bool(ref and songlib.get_song(*ref))
    if number:
        return number.isdecimal() and bool(hymnal.get_by_number(int(number), item.get("hymn_lang", "en")))
    # An unassigned song placeholder is allowed, but no invented lyric reference.
    return True


def merge_program(document, program_id, payload, *, creating=False, followups=False,
                  resolve_reference=reference_exists):
    object_fields(payload, PROGRAM_FIELDS | (FOLLOWUP_FIELDS if followups else set()), PROGRAM_FIELDS)
    name = text(payload["name"], "program name", 200, nonempty=True).strip()
    text(payload["time"], "program time", 64)
    if not isinstance(payload["items"], list) or len(payload["items"]) > 500:
        invalid("Program requires at most 500 items.")
    programs = document["service_programs"]
    stored = next((p for p in programs if p["id"] == program_id), None)
    if creating:
        new_uuid(program_id)
        if stored or program_id in document["_preparation"]["trash"]:
            invalid("Program ID already exists.", "id_exists", 409)
    elif stored is None:
        invalid("Program not found.", "program_not_found", 404)
    stored = stored or {"id": program_id, "items": []}
    originals = {i["item_id"]: i for i in stored["items"]}
    foreign_ids = {i["item_id"] for p in programs if p["id"] != program_id for i in p["items"]}
    items, seen = [], set()
    for incoming in payload["items"]:
        if not isinstance(incoming, dict) or not valid_id(incoming.get("item_id")):
            invalid("Each item requires a stable ID.")
        item_id = incoming["item_id"]
        if item_id in seen or item_id in foreign_ids:
            invalid("Duplicate or foreign item ID.")
        seen.add(item_id)
        original = originals.get(item_id)
        item_type = incoming.get("type")
        if not isinstance(item_type, str) or not item_type or len(item_type) > 64:
            invalid("Invalid preparation item type.")
        if item_type not in ITEM_FIELDS:
            if original is None or item_type != original.get("type"):
                invalid("This item type can only be managed locally.", "unsupported_item")
            # Opaque rows may be sent as ID/type references or exact stored values.
            if any(k not in original or v != original[k] for k, v in incoming.items()):
                invalid("Media and unknown item properties are managed locally.", "unsupported_item")
            items.append(deepcopy(original))
            continue
        object_fields(incoming, ITEM_FIELDS[item_type], {"item_id", "type"})
        if original is None:
            new_uuid(item_id)
        elif original.get("type") != item_type:
            invalid("Item type changes require a new item ID.", "unsupported_item")
        validate_item_fields(incoming)
        merged = {**deepcopy(original or {}), **deepcopy(incoming)}
        if "minutes" in incoming:
            merged["allotted_minutes"] = incoming["minutes"]
        if item_type == "song":
            refs = ("lyrics_key", "hymn_number", "hymn_lang")
            if original is None or any(merged.get(k) != original.get(k) for k in refs):
                if not resolve_reference(merged):
                    invalid("Song reference does not exist in the local catalog.")
            if isinstance(merged.get("hymn_number"), str) and merged['hymn_number'].isdecimal() and not merged.get("lyrics_key"):
                merged["lyrics_key"] = f"{merged.get('hymn_lang', 'en')}-{int(merged['hymn_number'])}"
        items.append(merged)
    result = {**deepcopy(stored), "name": name, "time": payload["time"], "items": items}
    for field in FOLLOWUP_FIELDS & payload.keys():
        value = payload[field]
        if field == "service_date":
            text(value, field, 10)
            if value:
                try:
                    if date.fromisoformat(value).isoformat() != value:
                        raise ValueError()
                except ValueError:
                    invalid("Invalid service date.")
        else:
            text(value, field, 64)
            value = value.strip()
        # Kept separately in server metadata by service, never in program payload.
    candidate = deepcopy(document)
    if creating:
        candidate["service_programs"].append(result)
    else:
        candidate["service_programs"] = [result if p["id"] == program_id else p for p in programs]
    validate_document(candidate)
    return result


def catalog(document, *, kind, lang="en", offset=0, limit=50, query=""):
    if (type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100
            or not isinstance(query, str) or len(query) > 100):
        invalid("Invalid catalog pagination.")
    if kind == "hymns":
        if lang not in ("en", "tl"):
            invalid("Invalid hymn language.")
        # Existing read-only local metadata reader; never return lyrics bodies.
        number_query = query.strip().removeprefix('#').strip()
        matches = (hymnal.search_by_number_prefix(number_query, limit=10_000, lang=lang)
                   if number_query.isdecimal() else hymnal.search_titles(query, limit=10_000, lang=lang))
        entries = [{**entry, "number": str(entry["number"]), "lang": lang} for entry in matches]
    elif kind == "songs":
        entries = [{**row, "key": f"lib:{row['collection']}:{row['slug']}"}
                   for row in songlib.list_songs() if query.casefold() in row["title"].casefold()]
    elif kind == "participants":
        names = {}
        for program in document["service_programs"]:
            for item in program["items"]:
                if item.get("type") == "participant":
                    name = item.get("participant", "").strip()
                    if name and query.casefold() in name.casefold():
                        names.setdefault(name.casefold(), name)
        entries = [{"name": names[key]} for key in sorted(names)]
    else:
        invalid("Unknown catalog kind.")
    return {"entries": entries[offset:offset + limit], "total": len(entries), "offset": offset, "limit": limit}

# LAN forms also edit display/media properties; these are NEVER accepted remotely.
LAN_ITEM_FIELDS = COMMON | {"allotted_minutes", "part", "participant", "hymn_number", "hymn_lang", "lyrics_key",
    "content", "font_size", "text_align", "part_font_size", "url", "media_type", "autoplay", "loop", "mute"}


def merge_local_document(document, incoming):
    if not isinstance(incoming, dict):
        invalid("Local preparation document must be an object.")
    incoming = {k: v for k, v in incoming.items() if k != "_preparation"}
    object_fields(incoming, LAN_ROOT_FIELDS, {"service_programs"})
    result = deepcopy(document)
    for field in LAN_ROOT_FIELDS - {"service_programs", "service_team"}:
        if field in incoming:
            result[field] = text(incoming[field], field, 200)
    if "service_team" in incoming:
        team = incoming["service_team"]
        if not isinstance(team, list) or len(team) > 100:
            invalid("Invalid service team.")
        for member in team:
            object_fields(member, {"role", "name"}, {"role", "name"})
            text(member["role"], "role", 200)
            text(member["name"], "name", 200)
        existing_team = {member.get("role"): member for member in document.get("service_team", [])
                         if isinstance(member, dict) and isinstance(member.get("role"), str)}
        result["service_team"] = [{**deepcopy(existing_team.get(member["role"], {})), **deepcopy(member)} for member in team]
    programs = incoming["service_programs"]
    if not isinstance(programs, list):
        invalid("Invalid local program list.")
    old_programs = {p["id"]: p for p in document["service_programs"]}
    old_items = {i["item_id"]: p["id"] for p in document["service_programs"] for i in p["items"]}
    result["service_programs"] = []
    for program in programs:
        object_fields(program, {"id", "name", "time", "items"}, {"id", "name", "time", "items"})
        pid = program["id"]
        if not valid_id(pid):
            invalid("Invalid local program ID.")
        old = old_programs.get(pid)
        if old is None:
            new_uuid(pid)
            if pid in document["_preparation"]["trash"]:
                invalid("Program ID is retained in trash.", "id_exists", 409)
        merged = {**deepcopy(old or {}), "id": pid,
                  "name": text(program["name"], "program name", 200, nonempty=True).strip(),
                  "time": text(program["time"], "program time", 64), "items": []}
        originals = {i["item_id"]: i for i in (old or {}).get("items", [])}
        if not isinstance(program["items"], list):
            invalid("Invalid local items.")
        for item in program["items"]:
            object_fields(item, LAN_ITEM_FIELDS, {"item_id", "type"})
            item_id = item["item_id"]
            if not valid_id(item_id) or (item_id in old_items and old_items[item_id] != pid):
                invalid("Invalid or foreign local item ID.")
            original = originals.get(item_id)
            if original is None:
                new_uuid(item_id)
            known_types = {"participant", "song", "content", "media", "video", "image"}
            if original is not None and original.get("type") not in known_types:
                merged["items"].append(deepcopy(original))
                continue
            if item["type"] not in known_types:
                if original is None or item["type"] != original.get("type"):
                    invalid("Unsupported local item type.", "unsupported_item")
                # Legacy form cannot safely interpret unknown future rows.
                merged["items"].append(deepcopy(original))
                continue
            local = {**deepcopy(original or {}), **deepcopy(item)}
            # Canonical minutes and existing LAN duration must agree.
            if "allotted_minutes" in item:
                if type(item["allotted_minutes"]) is not int or not 1 <= item["allotted_minutes"] <= 240:
                    invalid("Invalid local planned duration.")
                if "minutes" in local:
                    local["minutes"] = item["allotted_minutes"]
            validate_item_fields({k: v for k, v in local.items() if k not in {"hymn_lang", "hymn_number", "lyrics_key"}})
            for flag in ("autoplay", "loop", "mute"):
                if flag in item and type(item[flag]) is not bool:
                    invalid("Invalid local playback property.")
            for field in ("url", "lyrics_key"):
                if field in item:
                    text(item[field], field, 2048)
            if "font_size" in item and item["font_size"] not in ("sm", "md", "lg", "xl"):
                invalid("Invalid content size.")
            if "part_font_size" in item and item["part_font_size"] not in ("sm", "md", "lg", "xl"):
                invalid("Invalid part size.")
            if "text_align" in item and item["text_align"] not in ("left", "center", "right"):
                invalid("Invalid content alignment.")
            merged["items"].append(local)
        result["service_programs"].append(merged)
    validate_document(result)
    return result
