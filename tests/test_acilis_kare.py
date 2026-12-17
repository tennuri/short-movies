import json

import acilis_kare
import karakter_kimlik
import pytest
import video_uret

BIBLE = {"characters": [
    {"id": "k1", "name": "Ali", "visual": "A nine-year-old boy with dark hair, wearing a vest."},
    {"id": "k2", "name": "Can", "visual": "An old man with a grey moustache."},
    {"id": "at", "name": "Tosun", "visual": "A large chestnut-brown bay horse with a black mane, a thick tail."}],
    "locations": [{"id": "m1", "visual": "A dim stone stable"}]}


def _plan(n, kisiler, scene="S01"):
    return {"shot": n, "scene": scene, "characters": kisiler, "size": "medium shot", "angle": "eye level",
            "movement": "static", "action": "Ali walks in", "lighting": "soft", "audio": "", "dialogue": None,
            "duration_s": 6, "lip_sync": False, "location": "m1"}


def _grup(no, ilk, son=None):
    return {"grup": no, "shots": [ilk["shot"]], "scene": ilk["scene"], "ilk_plan": ilk, "son_plan": son or ilk,
            "sure_s": 6, "prompt": "p"}


@pytest.fixture(autouse=True)
def kimlik(tmp_path, monkeypatch):
    for k in ("k1", "k2", "at"):
        (tmp_path / f"{k}.png").write_bytes(b"x")
    monkeypatch.setattr(karakter_kimlik, "REFERANS_KLASORU", tmp_path)
    monkeypatch.setattr(karakter_kimlik, "LORA", {})


def test_hangi_gruplar_acilis_alir():
    g = [_grup(1, _plan(1, ["k1"])), _grup(2, _plan(2, ["k1"])), _grup(3, _plan(3, ["k1", "k2"])),
         _grup(4, _plan(4, [])), _grup(5, _plan(5, ["k1"], "S02"))]
    r = acilis_kare.acilis_gruplari(g)
    assert r == {1: {"referans": ["k1"]}, 3: {"referans": ["k2", "k1"]}, 5: {"referans": ["k1"]}}


def test_lorali_karakter_referans_almaz(monkeypatch):
    monkeypatch.setattr(karakter_kimlik, "LORA", {"k1": {"dosya": "ali.safetensors", "guc": 1.0, "tetik": "ali_x"}})
    assert acilis_kare.acilis_gruplari([_grup(1, _plan(1, ["k1"]))]) == {}
    r = acilis_kare.acilis_gruplari([_grup(1, _plan(1, ["k1", "k2"]))])
    assert r[1]["referans"] == ["k2"]


def test_prompt_ve_hayvan():
    p = acilis_kare.acilis_promptu(_grup(3, _plan(3, ["k1", "at"])), {"referans": ["k1", "at"]}, BIBLE)
    assert "Ali is the person in Picture 1" in p and "Tosun is the horse or animal in Picture 2" in p
    assert "from the waist up" in p
    assert "no rider" in karakter_kimlik.referans_promptu(BIBLE["characters"][2])
    assert "real child actor" in karakter_kimlik.referans_promptu(BIBLE["characters"][0])


def test_video_acilis_karesinden_baslar(tmp_path, monkeypatch):
    monkeypatch.setattr(karakter_kimlik, "LORA", {"k2": {"dosya": "can.safetensors", "guc": 0.9, "tetik": "can_x"}})
    acilis = tmp_path / "acilis"
    acilis.mkdir()
    (acilis / "grup_01.png").write_bytes(b"x")
    veri = {"shots": [_plan(1, ["k1", "k2"])]}
    r = video_uret.uret_multishot(veri, BIBLE, tmp_path / "klipler", dry_run=True, acilis=acilis)
    g = r["gruplar"]["1"]
    assert g["kip"] == "i2v-acilis" and g["lora"] == ["can.safetensors"] and "can_x" in g["prompt"]
    wf = json.loads((tmp_path / "klipler" / "grup_01_workflow.json").read_text(encoding="utf-8"))
    assert max(v["inputs"]["strength"] for v in wf.values() if v["class_type"] == "LTXVImgToVideoInplace") == 0.8
    assert next(v for v in wf.values() if v.get("_meta", {}).get("title") == "Switch to Text to Video?")["inputs"]["value"] is False


def test_yakin_planda_yalniz_eylemdeki_kisi():
    ilk = dict(_plan(1, ["k1", "k2"]), size="close-up", action="Can looks up")
    assert acilis_kare.acilis_gruplari([_grup(1, ilk)], BIBLE)[1]["referans"] == ["k2"]


def test_yetiskin_cocuk_oyuncu_sayilmaz():
    c = {"id": "b", "name": "Babam", "visual": "A 42-year-old farm owner with a beard."}
    assert "child actor" not in karakter_kimlik.referans_promptu(c)


def test_geri_donen_kisi_yeniden_referanslanir():
    # k2 önceki klibin son planında yok: son kare onu taşıyamaz. Yalnız hayvan eklenirse klip sürer.
    g = [_grup(1, _plan(1, ["k1", "k2"]), _plan(2, ["k1"])), _grup(2, _plan(3, ["k1", "k2"])),
         _grup(3, _plan(4, ["k1", "k2", "at"]))]
    assert acilis_kare.acilis_gruplari(g, BIBLE) == {1: {"referans": ["k1", "k2"]}, 2: {"referans": ["k2", "k1"]}}
