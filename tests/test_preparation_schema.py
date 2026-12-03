from copy import deepcopy
import uuid
import pytest
from preparation_schema import catalog, merge_program
from preparation_store import PreparationError
from test_preparation_store import document, store, payload


def test_cloud_hymn_selection_gets_local_lyrics_key_at_save(store):
    body = payload()['program']
    body['items'] = [{'item_id':str(uuid.uuid4()), 'type':'song', 'title':'Hymn',
                      'hymn_number':'7', 'hymn_lang':'en', 'lyrics_key':''}]
    saved = merge_program(store.read(), 'service', body)
    assert saved['items'][0]['lyrics_key'] == 'en-7'
    # Subsequent edits to the resolved reference remain valid.
    doc = store.read()
    doc['service_programs'][0] = saved
    body['items'][0]['lyrics_key'] = 'en-7'
    assert merge_program(doc, 'service', body)['items'][0]['lyrics_key'] == 'en-7'


@pytest.mark.parametrize('query', ['7', '#7'])
def test_local_catalog_search_accepts_hymn_numbers(store, query):
    result = catalog(store.read(), kind='hymns', query=query, lang='en')
    assert result['entries'][0]['number'] == '7'
    assert all(row['number'].startswith('7') for row in result['entries'])


@pytest.mark.parametrize("field,value", [("name", ""), ("name", "a" * 201), ("time", 17), ("items", None), ("_preparation", {}), ("media_url", "/x")])
def test_program_allowlist_and_types(store, field, value):
    body = payload()["program"]
    body[field] = value
    with pytest.raises(PreparationError): merge_program(store.read(), "service", body)


@pytest.mark.parametrize("field,value", [("participant", "a" * 201), ("title", 4), ("timed", 1), ("enabled", "true"), ("minutes", True), ("minutes", 0), ("minutes", 241), ("config", {}), ("url", "https://bad.invalid"), ("item_id", "not-a-uuid")])
def test_item_types_and_allowlist(store, field, value):
    body = payload()["program"]
    body["items"][0][field] = value
    with pytest.raises(PreparationError): merge_program(store.read(), "service", body)


def test_preserves_unknown_fields_unicode_and_root(store):
    doc, body = store.read(), payload()["program"]
    before = deepcopy(doc)
    body["items"][0]["participant"] = "José · 祈禱"
    result = merge_program(doc, "service", body)
    assert result["extension"] == 5 and result["items"][0]["extension"] == {"keep": 7}
    assert result["items"][0]["participant"] == "José · 祈禱" and doc == before


@pytest.mark.parametrize("change", ["duplicate", "foreign", "missing", "type"])
def test_rejects_duplicate_foreign_missing_and_converted_items(store, change):
    doc, body = store.read(), payload()["program"]
    if change == "duplicate": body["items"] *= 2
    elif change == "foreign": doc["service_programs"][1]["items"] = [deepcopy(body["items"][0])]
    elif change == "missing": del body["items"][0]["item_id"]
    else: body["items"][0]["type"] = "content"
    with pytest.raises(PreparationError): merge_program(doc, "service", body)


@pytest.mark.parametrize("kind", ["media", "video", "image", "future"])
def test_opaque_rows_preserved_and_reordered_but_never_modified(store, kind):
    doc, body = store.read(), payload()["program"]
    opaque = {"item_id": "asset", "type": kind, "url": "/media/example", "autoplay": True, "future": 8}
    doc["service_programs"][0]["items"].append(opaque)
    body["items"].insert(0, {"item_id": "asset", "type": kind})
    assert merge_program(doc, "service", body)["items"][0] == opaque
    body["items"][0]["url"] = "/different"
    with pytest.raises(PreparationError) as error: merge_program(doc, "service", body)
    assert error.value.code == "unsupported_item"
    body["items"].pop(0)
    assert len(merge_program(doc, "service", body)["items"]) == 1


def test_remote_cannot_create_media(store):
    body = payload()["program"]
    body["items"] = [{"item_id": str(uuid.uuid4()), "type": "media", "url": "/x"}]
    with pytest.raises(PreparationError) as error: merge_program(store.read(), "service", body)
    assert error.value.code == "unsupported_item"


def test_new_content_and_participant_placeholders(store):
    body = payload()["program"]
    body["items"] += [{"item_id": str(uuid.uuid4()), "type": "content", "content": "Paragraph", "enabled": True},
                      {"item_id": str(uuid.uuid4()), "type": "participant", "participant": ""}]
    assert len(merge_program(store.read(), "service", body)["items"]) == 3


@pytest.mark.parametrize("lang", ["en", "tl"])
def test_song_reference_resolves_real_local_hymnal(store, lang):
    body = payload()["program"]
    body["items"] = [{"item_id": str(uuid.uuid4()), "type": "song", "hymn_number": "1", "hymn_lang": lang}]
    assert merge_program(store.read(), "service", body)["items"][0]["hymn_number"] == "1"


@pytest.mark.parametrize("reference", [{"hymn_number": "999999"}, {"hymn_number": 1}, {"hymn_lang": "../../etc"}, {"lyrics_key": "lib:missing:missing"}])
def test_invalid_song_reference(store, reference):
    body = payload()["program"]
    body["items"] = [{"item_id": str(uuid.uuid4()), "type": "song", **reference}]
    with pytest.raises(PreparationError): merge_program(store.read(), "service", body)


def test_catalog_metadata_and_paging(store):
    result = catalog(store.read(), kind="hymns", limit=2, offset=1)
    assert len(result["entries"]) == 2 and result["total"] > 100
    assert set(result["entries"][0]) == {"number", "title", "lang"}
    songs = catalog(store.read(), kind="songs", query="Jesus Is My Captain")
    assert songs["total"] >= 1 and songs["entries"][0]["key"].startswith("lib:")
    assert "stanzas" not in songs["entries"][0]


@pytest.mark.parametrize("arguments", [{"limit": 101}, {"offset": -1}, {"query": "a" * 101}, {"lang": "../en"}, {"limit": True}])
def test_catalog_bounds(store, arguments):
    with pytest.raises(PreparationError): catalog(store.read(), kind="hymns", **arguments)


def test_participant_suggestions_are_current_local_deduplicated_names(store):
    doc = store.read()
    doc["service_programs"][1]["items"] = [{"item_id": "another", "type": "participant", "participant": "JOSÉ"}]
    assert catalog(doc, kind="participants")["entries"] == [{"name": "José"}]


def test_remote_minutes_updates_existing_local_duration_field(store):
    body = payload()["program"]
    body["items"][0]["minutes"] = 12
    item = merge_program(store.read(), "service", body)["items"][0]
    assert item["minutes"] == item["allotted_minutes"] == 12


@pytest.mark.parametrize('kind', [None, {}, [], 1])
def test_malformed_item_type_is_validation_error_not_worker_exception(kind):
    from preparation_schema import merge_program
    from preparation_store import PreparationError
    document={'service_programs':[{'id':'service','name':'Service','time':'','items':[]}],
              '_preparation':{'trash':{}}}
    with pytest.raises(PreparationError) as error:
        merge_program(document,'service',{'name':'Service','time':'','items':[
            {'item_id':str(uuid.uuid4()),'type':kind}]})
    assert error.value.status==422
